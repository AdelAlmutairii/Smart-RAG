"""Talks to Qwen through any OpenAI-compatible server: LM Studio, Ollama, llama.cpp, vLLM."""

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor

import jsonschema
import openai

from .config import LLM

USUAL_PORTS = {1234: "LM Studio", 11434: "Ollama", 8080: "llama.cpp", 8000: "vLLM"}
CONTEXT = 8192  # tokens for one request and its reply


class ModelNotFound(Exception):
    """No server answered, or none of them offers a Qwen model."""


class BadReply(Exception):
    """Qwen answered, but not with JSON that fits the schema."""


class Qwen:
    def __init__(self, settings: LLM):
        self.url, self.model = find_model(settings)
        self._client = openai.OpenAI(base_url=self.url, api_key=settings.api_key, timeout=settings.timeout_seconds)
        self.parallel = settings.parallel
        self._slots = threading.Semaphore(settings.parallel)
        self._route = self._pick_route()

    @property
    def thinks_first(self) -> bool:
        return self._route == self._thinking

    def json(self, system: str, user: str, schema: dict, max_tokens: int = 1200) -> dict:
        """Asks for a reply that fits `schema`. Raises BadReply if two attempts fail."""
        problem = None
        for temperature, room in ((0, max_tokens), (0.4, max_tokens * 2)):
            try:
                with self._slots:
                    reply = self._route(system, user, schema, room, temperature)
                return parse(reply, schema)
            except BadReply as error:
                problem = error
            except openai.APITimeoutError:
                problem = BadReply("the model server took too long to answer")
        raise problem

    def text(self, system: str, user: str, max_tokens: int = 800) -> str:
        with self._slots:
            return without_thinking(self._route(system, user, None, max_tokens, 0)).strip()

    # Qwen's "thinking" makes each call many times slower, and filling a table needs hundreds of
    # calls. Servers and model files disagree on how to switch it off, so try the ways in order.

    def _pick_route(self):
        colour = {"type": "string", "enum": ["blue", "green"]}
        schema = {"type": "object", "properties": {"colour": colour}, "required": ["colour"]}
        for route in ((self._ollama,) if self._is_ollama() else ()) + (self._chat, self._raw):
            try:
                parse(route('Reply with JSON like {"colour": "blue"}.', "What colour is grass?", schema, 60, 0), schema)
                return route
            except (BadReply, openai.BadRequestError, openai.NotFoundError, openai.UnprocessableEntityError):
                continue
        return self._thinking

    def _is_ollama(self) -> bool:
        try:
            reply = self._client.with_options(base_url=self._root, max_retries=0).get("/api/version", cast_to=object)
        except openai.OpenAIError:
            return False
        return isinstance(reply, dict) and "version" in reply

    @property
    def _root(self) -> str:
        return self.url.removesuffix("/v1")

    def _ollama(self, system, user, schema, max_tokens, temperature) -> str:
        """Ollama's own endpoint. The general one below cannot say how much context it needs, and Ollama
        silently cuts off what does not fit in its default."""
        reply = self._client.with_options(base_url=self._root).post(
            "/api/chat",
            cast_to=object,
            body={
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "stream": False,
                "think": False,
                "options": {"num_ctx": CONTEXT, "num_predict": max_tokens, "temperature": temperature},
                **({"format": schema} if schema else {}),
            },
        )
        message = reply.get("message") if isinstance(reply, dict) else None
        return message.get("content") or "" if message else ""

    def _chat(self, system, user, schema, max_tokens, temperature, **options) -> str:
        """The normal chat endpoint, with both common spellings of "do not think first"."""
        no_thinking = {"chat_template_kwargs": {"enable_thinking": False}, "reasoning_effort": "none"}
        reply = self._client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            max_tokens=max_tokens,
            temperature=temperature,
            extra_body=options.get("extra_body", no_thinking),
            **({"response_format": response_format(schema)} if schema else {}),
        )
        message = reply.choices[0].message
        # Some servers file the whole reply under "reasoning" and leave the content empty.
        return message.content or getattr(message, "reasoning_content", None) or getattr(message, "reasoning", None) or ""

    def _raw(self, system, user, schema, max_tokens, temperature) -> str:
        """Plain completion with Qwen's chat format written out by hand. Some Qwen model files have a
        template that always opens a <think> block, whatever the request says; this goes around it."""
        prompt = (
            f"<|im_start|>system\n{system}<|im_end|>\n<|im_start|>user\n{user}<|im_end|>\n"
            "<|im_start|>assistant\n<think>\n\n</think>\n\n"
        )
        reply = self._client.completions.create(
            model=self.model,
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            stop=["<|im_end|>"],
            # llama.cpp reads "json_schema" here, vLLM reads "response_format".
            extra_body={"json_schema": schema, "response_format": response_format(schema)} if schema else {},
        )
        return reply.choices[0].text

    def _thinking(self, system, user, schema, max_tokens, temperature) -> str:
        """Last resort: let Qwen think, and leave room for it."""
        return self._chat(system, user, schema, max_tokens + 6000, temperature, extra_body={})


def explain(error: Exception) -> str:
    """Says what went wrong in words that help."""
    if isinstance(error, openai.APITimeoutError):
        return "The model server took too long to answer."
    if isinstance(error, openai.APIConnectionError):
        return "The connection to the model server was lost."
    if isinstance(error, openai.APIStatusError):
        return (
            f"The model server refused a request ({error.message}). If the text was too long for it, give the model "
            f"a context of at least {CONTEXT} tokens per request, or lower reading.window_chars in data/settings.yaml."
        )
    if "DLL load failed" in str(error) or getattr(error, "winerror", None) in (126, 127, 1114):
        return (
            "A part of Windows that this app needs is missing or too old. Install the Visual C++ Redistributable from "
            "https://aka.ms/vs/17/release/vc_redist.x64.exe and start the app again."
        )
    return str(error) or type(error).__name__


def response_format(schema: dict) -> dict:
    return {"type": "json_schema", "json_schema": {"name": "reply", "strict": True, "schema": schema}}


def without_thinking(text: str) -> str:
    return re.sub(r"^.*</think>", "", text, flags=re.DOTALL)


def parse(text: str, schema: dict) -> dict:
    text = without_thinking(text)
    try:
        data = json.loads(text[text.index("{") : text.rindex("}") + 1])
        jsonschema.validate(data, schema)
    except (ValueError, jsonschema.ValidationError) as error:
        raise BadReply(f"not usable JSON ({str(error).splitlines()[0]}): {text[:200]!r}") from None
    return data


def find_model(settings: LLM) -> tuple[str, str]:
    """Returns the address of the server and the name of the Qwen model it offers."""
    auto = settings.base_url == "auto"
    # Not "localhost": Windows first tries that as an IPv6 address, which costs two seconds every time.
    urls = [f"http://127.0.0.1:{port}/v1" for port in USUAL_PORTS] if auto else [settings.base_url.rstrip("/")]

    def ask(url):
        try:
            client = openai.OpenAI(base_url=url, api_key=settings.api_key, timeout=3 if auto else 15, max_retries=0)
            return [(url, model.id) for model in client.models.list().data]
        except openai.OpenAIError:
            return []

    with ThreadPoolExecutor() as pool:
        offers = [offer for found in pool.map(ask, urls) for offer in found]
    if not offers:
        tried = ", ".join(USUAL_PORTS.values()) + " on this machine" if auto else urls[0]
        raise ModelNotFound(f"No model server answered (tried {tried}).")
    if settings.model != "auto":
        return next((o for o in offers if o[1] == settings.model), (offers[0][0], settings.model))
    suitable = [o for o in offers if _is_suitable(o[1].lower())]
    if not suitable:
        names = ", ".join(sorted({name for _, name in offers}))
        raise ModelNotFound(
            f"The model server has no Qwen model that runs locally. It offers: {names}. To use one of these, fill in its name."
        )
    return max(suitable, key=lambda offer: _preference(offer[1].lower()))


def _is_suitable(name: str) -> bool:
    """Ollama also offers models that run on its own servers, such as "qwen3.5:cloud". The documents would be
    sent there, so these are only used if someone fills in the name."""
    return "qwen" in name and not re.search("embed|rerank|cloud$", name)


def _preference(name: str) -> tuple[bool, float]:
    """A server may list every model it has on disk: prefer the 4B, then the newest version."""
    version = re.search(r"qwen[-_ ]?(\d+(?:\.\d+)?)", name)
    return bool(re.search(r"(?<![a-z\d.])4b", name)), float(version.group(1)) if version else 0.0

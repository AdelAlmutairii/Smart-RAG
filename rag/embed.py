"""Turns text into vectors, so that passages can be found by meaning. Runs inside this program."""

import os
import threading


class Embedder:
    def __init__(self, model: str):
        os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")  # Windows has none; it works without
        os.environ.setdefault("HF_HUB_VERBOSITY", "error")  # else it asks for an account, which is not needed
        # Keeps a harmless warning about semaphores out of sight when a run is stopped with Ctrl+C.
        os.environ.setdefault("PYTHONWARNINGS", "ignore::UserWarning:multiprocessing.resource_tracker")
        from sentence_transformers import SentenceTransformer  # slow to import, so only when needed
        from sentence_transformers.util import get_device_name
        from transformers.utils import logging

        logging.disable_progress_bar()  # only the one for loading; a first download still shows its progress
        # Without a graphics chip, the format that the model is stored in is seven times slower than this one.
        options = {"model_kwargs": {"dtype": "float32"}} if get_device_name() == "cpu" else {}
        try:
            self._model = SentenceTransformer(model, local_files_only=True, **options)  # does not ask for updates
        except ImportError:
            raise
        except Exception:  # not downloaded yet, or only in part
            self._model = SentenceTransformer(model, **options)
        self._lock = threading.Lock()  # a question can come in while documents are being indexed

    # Questions and passages are encoded differently: many models expect an instruction before a question.

    def passages(self, texts: list[str]):
        with self._lock:
            return self._model.encode_document(texts, batch_size=8, normalize_embeddings=True, show_progress_bar=False)

    def question(self, text: str):
        with self._lock:
            return self._model.encode_query(text, normalize_embeddings=True, show_progress_bar=False)

// The page. It asks the program for data and shows it; it decides nothing by itself.
// Text from documents and from Qwen always goes in as text, never as HTML.

const $ = (id) => document.getElementById(id);

/** Makes an element: h("p", { className: "note", onclick: f }, "text", child) */
function h(tag, properties = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name in node) node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.flat().filter((child) => child != null && child !== false));
  return node;
}

async function api(path, method = "GET", body) {
  const files = body instanceof FormData;
  const headers = body && !files ? { "Content-Type": "application/json" } : {};
  let response;
  try {
    response = await fetch(`/api/${path}`, { method, headers, body: files ? body : body && JSON.stringify(body) });
  } catch {
    throw new Error("The app does not answer. If you closed its window, start it again; this page then carries on.");
  }
  if (response.ok) return response.json();
  const { detail } = await response.json().catch(() => ({}));
  const message = typeof detail === "string" ? detail : "Something went wrong. The window in which the app runs shows the details.";
  throw Object.assign(new Error(message), { status: response.status });
}

const count = (number, noun) => `${number.toLocaleString("en")} ${noun}${number === 1 ? "" : "s"}`;

let status = null;
let table = { columns: [], documents: [], unreadable: [] };

// Status: what is ready, and what is going on

let timer;
async function refresh() {
  clearTimeout(timer);
  let wait = 10000;
  try {
    const before = status;
    status = await api("status");
    const changed = (s) => JSON.stringify([s?.documents, s?.columns, s?.cells, s?.reading.running, s?.folder]);
    if (changed(before) !== changed(status)) {
      table = await api("table");
      showTable();
      if (!columnsChanged) showColumns();
    }
    showChats();
    showStatus();
    if (versionOf(openChat()) !== shown.version) await showChat();
    if (status.reading.running || status.embedder.state === "loading" || status.qwen.state === "loading" || status.chats.some((chat) => chat.waiting)) wait = 1000;
    else if (status.qwen.state === "missing") wait = 4000;
  } catch (error) {
    notice(h("p", { className: "problem" }, error.message));
    wait = 4000;
  }
  clearTimeout(timer);
  timer = setTimeout(refresh, wait);
}

function showStatus() {
  const { qwen, embedder, reading, cells } = status;
  $("model").className = `quiet ${qwen.state}`;
  $("model-name").textContent = { ready: qwen.name, loading: "Looking for Qwen", missing: "Qwen not found" }[qwen.state];
  $("document-count").textContent = status.documents || "";
  $("column-count").textContent = status.columns || "";
  $("connection-state").textContent = qwen.state === "ready" ? `Connected to ${qwen.name} at ${qwen.found_at}.` : qwen.problem || "Looking for Qwen.";
  $("ask-button").disabled = qwen.state !== "ready";
  if (document.activeElement.form !== $("connection-form")) {
    $("address").value = qwen.base_url === "auto" ? "" : qwen.base_url;
    $("model-choice").value = qwen.model === "auto" ? "" : qwen.model;
  }

  step("step-qwen", qwen.state === "ready", qwen.state === "ready" ? `Connected to ${qwen.name}.` : qwen.state === "loading" ? "Looking for it." : "Not found on this computer yet.");
  $("setup").hidden = qwen.state === "ready";
  step("step-search", embedder.state === "ready", { ready: "Ready.", loading: "Loading. The first time, this downloads 1.2 GB.", missing: embedder.problem }[embedder.state]);

  const again = (label) => h("button", { type: "button", onclick: () => api("read", "POST").then(refresh) }, label);
  const open = cells.total - cells.read;
  if (!status.documents && !reading.running) notice();
  else if (qwen.state === "missing") notice(h("p", {}, `Qwen does not answer${open ? `, so ${count(open, "cell")} cannot be filled yet` : ""}. Start it, and this page carries on by itself.`), h("button", { type: "button", onclick: () => $("connection").showModal() }, "How to set it up"));
  else if (embedder.state === "missing") notice(h("p", { className: "problem" }, `The search model could not be loaded. ${embedder.problem}`), again("Try again"));
  else if (reading.running) {
    const doing = embedder.state === "loading" ? "Loading the search model. The first time, this downloads 1.2 GB." : reading.message && `Last: ${reading.message}.`;
    notice(h("p", { dir: "auto" }, `Reading documents: ${cells.read} of ${count(cells.total, "cell")} done. ${doing}`),
      h("button", { type: "button", onclick: () => api("pause", "POST").then(refresh) }, "Pause"),
      h("progress", { max: cells.total || 1, value: cells.read, "aria-label": "Cells filled" }));
  } else if (reading.problem) notice(h("p", { className: "problem" }, reading.problem), again("Try again"));
  else if (reading.paused && open) notice(h("p", {}, `Paused with ${count(open, "cell")} to go.`), again("Continue"));
  else if (!status.columns) notice(h("p", {}, "There are no columns yet, so questions go by meaning alone."), h("button", { type: "button", onclick: () => (location.hash = "/columns") }, "Define columns"));
  else if (qwen.slow) notice(h("p", {}, "This model thinks before every reply and could not be stopped from doing so, so everything will be slow."));
  else notice();
  showPage();
}

function notice(...content) {
  $("notice").hidden = !content.length;
  $("notice").replaceChildren(...content);
}

function step(id, done, text) {
  $(id).classList.toggle("done", done);
  $(id).querySelector("p").textContent = text;
}

const openPage = () => ["documents", "columns"].find((name) => location.hash === `#/${name}`) ?? "ask";
const openChat = () => location.hash.match(/^#\/chat\/(\w+)$/)?.[1];

function showPage() {
  const page = openPage(), chat = openChat();
  const isNew = status && !chat && !status.documents && !table.unreadable.length && !status.reading.running;
  $("welcome").hidden = page !== "ask" || !isNew;
  $("ask").hidden = page !== "ask" || isNew;
  $("greeting").hidden = Boolean(chat);
  $("thread").hidden = !chat;
  for (const name of ["documents", "columns"]) $(name).hidden = page !== name;
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === (chat ? location.hash : `#/${page}`)) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

// The side

const narrow = matchMedia("(max-width: 860px)");
function showSide(flipped) {
  document.body.classList.toggle("flipped", flipped);
  $("menu").setAttribute("aria-expanded", flipped === narrow.matches);
}
$("menu").addEventListener("click", () => showSide(!document.body.classList.contains("flipped")));
narrow.addEventListener("change", () => showSide(false));
const closeSide = () => narrow.matches && showSide(false);
$("shade").addEventListener("click", closeSide);
$("side").addEventListener("click", ({ target }) => {
  if (!target.closest("a")) return;
  closeSide();
  startTyping(); // also if this page was open already
});
addEventListener("keydown", ({ key }) => key === "Escape" && closeSide());

/** Not on a phone, where the keyboard would cover half of the page. */
const startTyping = () => narrow.matches || $("question").focus();

// Chats. The program keeps them; the page asks for the open one again when the status says that it has changed.

const versionOf = (id) => JSON.stringify(status?.chats.find((chat) => chat.id === id)) ?? "";

const rows = new Map(); // the list at the side, by chat

/** Changes only what is different: nothing is replaced under the pointer, and the keyboard keeps its place. */
function showChats() {
  $("chats-title").hidden = !status.chats.length;
  for (const [id, row] of rows) {
    if (status.chats.some((chat) => chat.id === id)) continue;
    row.remove();
    rows.delete(id);
  }
  const list = $("chats");
  status.chats.forEach((chat, place) => {
    if (!rows.has(chat.id)) rows.set(chat.id, chatRow(chat));
    const row = rows.get(chat.id);
    row.classList.toggle("waiting", chat.waiting > 0);
    if (list.children[place] !== row) list.insertBefore(row, list.children[place]);
  });
}

function chatRow({ id, name }) {
  const row = $("chat-row").content.firstElementChild.cloneNode(true);
  const [link, button] = row.children;
  link.href = `#/chat/${id}`;
  link.title = link.firstElementChild.textContent = name;
  button.title = `Delete "${name}"`;
  button.addEventListener("click", () => removeChat(id, name));
  return row;
}

function removeChat(id, name) {
  $("remove-chat-name").textContent = name;
  $("remove-chat-now").onclick = () => api(`chats/${id}`, "DELETE").then(() => {
    if (id === openChat()) location.replace("#/ask");
    refresh();
  }, (error) => alert(error.message));
  $("remove-chat").showModal();
}

let shown = { version: null, cards: new Map() }; // the open chat as it is on the page
let requests = 0;

/** Brings the open chat up to date. Answers that are there already are left alone, with whatever was unfolded in them. */
async function showChat() {
  if (openPage() !== "ask") return; // the chat waits behind the other pages as it is
  const id = openChat(), version = versionOf(id), request = ++requests;
  if (id !== shown.id) {
    shown = { id, version: null, cards: new Map() };
    $("thread").replaceChildren();
  }
  let questions = [];
  try {
    if (id) questions = await api(`chats/${id}`);
  } catch (error) {
    if (error.status !== 404) throw error;
    if (id === openChat()) location.replace("#/ask"); // it was removed in another window
    return;
  }
  if (request !== requests) return; // something newer is on its way
  shown.version = version;

  const before = shown.cards.size;
  for (const { id, question, only, asked, reply } of questions) {
    const card = shown.cards.get(id) ?? h("div", { className: "answer" });
    const state = reply ? reply.problem ?? "answered" : `asked at ${asked}`;
    if (card.state === state) continue;
    card.state = state;
    if (!shown.cards.has(id)) $("thread").append(h("article", { className: "turn" }, h("h2", { dir: "auto" }, question), card));
    shown.cards.set(id, card);
    if (!reply) {
      card.setAttribute("aria-live", "polite"); // for screen readers: the answer when it comes, but not every second until then
      card.replaceChildren(h("p", { className: "waiting", "aria-live": "off", "data-asked": asked }, "Searching"));
    } else if (!reply.problem) card.replaceChildren(...answer(reply, only));
    else card.replaceChildren(h("p", { className: "problem" }, reply.problem), h("button", { type: "button", onclick: () => askAgain(id) }, "Ask again"));
  }
  if (shown.cards.size > before) $("thread").lastElementChild.scrollIntoView();
}

setInterval(() => {
  for (const clock of document.querySelectorAll(".answer > .waiting")) clock.textContent = `Searching, ${Math.round(Date.now() / 1000 - clock.dataset.asked)} s`;
}, 1000);

const askAgain = (id) => api(`questions/${id}/again`, "POST").catch((error) => alert(error.message)).then(showChat).finally(refresh);

$("ask-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = $("question").value.trim(), here = openChat();
  if (!question) return;
  $("question").value = "";
  startTyping();
  let chat;
  try {
    ({ chat } = await api("ask", "POST", { question, only: $("only").value, chat: here }));
  } catch (error) {
    $("question").value ||= question; // so that it does not have to be typed again
    return alert(error.message);
  }
  if (!here && !openChat() && openPage() === "ask") location.hash = `/chat/${chat}`;
  else await showChat().catch(() => {}); // `refresh` tries again
  refresh();
});
$("question").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!$("ask-button").disabled) $("ask-form").requestSubmit();
});

function answer(reply, only) {
  const parts = [];
  const looked = [
    ...reply.conditions.map((condition) => h("span", { className: "from-columns", dir: "auto" }, condition)),
    reply.topic && h("span", { className: "by-meaning", dir: "auto" }, `about ${reply.topic}`),
  ];
  parts.push(h("p", { className: "looking-for" }, "Looked for ", looked.some(Boolean) ? looked : h("span", { className: "by-meaning" }, "the closest passages"),
    ` ${only ? `by ${only} only, ` : ""}in ${reply.seconds} s`));
  if (reply.set_aside) parts.push(h("p", {}, "No document meets these conditions, so this answer goes by meaning alone."));
  if (reply.unread) parts.push(h("p", {}, `${count(reply.unread, "cell")} had not been filled yet, so this may be incomplete.`));

  if (reply.result === "answer") {
    parts.push(h("div", { className: "text", dir: "auto" }, inWords(reply.text, reply.sources)));
    parts.push(...reply.notes.map((note) => h("p", { dir: "auto" }, `Note: ${note}.`)));
    const sources = reply.sources.map((source, index) => ({ ...source, number: index + 1 }));
    const cited = sources.filter(({ number }) => (reply.text.match(/\d+(?=[\d\s,]*\])/g) ?? []).includes(String(number)));
    const others = sources.filter((source) => !cited.includes(source));
    if (cited.length) parts.push(h("h3", {}, "Sources"), hits(cited));
    if (others.length) parts.push(more(`${cited.length ? "Also read" : "Read"} for this answer: ${count(others.length, "document")}`, [hits(others)]));
    const passages = sources.flatMap(({ number, passages }) => passages.map((text) =>
      h("div", { className: "quote", dir: "auto" }, h("strong", {}, `[${number}] `), text)));
    if (passages.length) parts.push(more("The passages it was written from", passages));
  } else {
    parts.push(...(reply.statistic ? calculation(reply) : [h("p", { className: "figure" }, `${reply.found.length} `, h("small", {}, `document${reply.found.length === 1 ? "" : "s"} found`))]));
    if (reply.found.length) parts.push(hits(reply.found));
    if (reply.undecided.length) parts.push(h("h3", {}, `${count(reply.undecided.length, "document")} cannot be decided, because a cell is blank`), hits(reply.undecided));
  }
  if (reply.left_out.length) {
    const nothing = !reply.found.length && reply.result !== "answer";
    const details = more(`${count(reply.left_out.length, "document")} left out for not meeting the conditions`, [hits(reply.left_out)]);
    details.open = nothing; // a wrong cell or a misread question can drop the right document
    parts.push(details);
  }
  if (reply.unchecked) parts.push(h("p", { className: "looking-for" }, `${count(reply.unchecked, "document")} with a needed blank not looked at again. To include more, raise search.max_checks in data/settings.yaml.`));
  return parts;
}

function calculation({ statistic, result }) {
  const { of, value, used, blank } = statistic;
  const basis = result === "highest" || result === "lowest" ? `in ${used.join(", ")}` : `over ${count(used.length, "document")}`;
  return [
    h("p", { className: "figure" }, value ?? "No value", " ", h("small", {}, value == null ? `for ${of} in the documents found` : `${result} ${of} ${basis}`)),
    blank.length && h("p", {}, `Not included, because ${of} is blank: ${blank.join(", ")}`),
  ].filter(Boolean);
}

const more = (title, content) => h("details", {}, h("summary", {}, title), ...content);

/** Plain text with the few things that Qwen likes to add: **bold**, bullets, and citations such as [2]. */
function inWords(text, sources) {
  return text.split(/\n+/).map((line) => h("p", { dir: "auto" }, line.replace(/^\s*[*-]\s+/, "• ").split(/(\*\*[^*]+\*\*|\[\d+(?:\s*,\s*\d+)*\])/).flatMap((piece) => {
    if (/^\*\*/.test(piece)) return h("strong", {}, piece.slice(2, -2));
    if (!/^\[\d/.test(piece)) return piece;
    return piece.match(/\d+/g).map((number) => {
      const source = sources[number - 1];
      return source ? h("button", { type: "button", className: "cite", title: source.name, onclick: () => showDocument(source.id) }, number) : `[${number}]`;
    });
  })));
}

function hits(list) {
  const numbered = "number" in list[0];
  const conditions = list[0].findings.map((finding) => finding.condition);
  return h("div", { className: "scroll" }, h("table", { className: "list" },
    h("thead", {}, h("tr", {}, numbered && h("th", { className: "number" }, "#"), h("th", {}, "document"), conditions.map((condition) => h("th", { dir: "auto" }, condition)), h("th", { className: "number" }, "closeness"))),
    h("tbody", {}, list.map((hit) => h("tr", {}, numbered && h("td", { className: "number" }, String(hit.number)), h("td", {}, nameOf(hit)),
      hit.findings.map((finding) => h("td", { dir: "auto" }, evidence(finding))), h("td", { className: "number" }, hit.closeness.toFixed(2)))))));
}

function evidence({ outcome, evidence: words, by_meaning }) {
  if (outcome === "unknown") return words ? h("span", { className: "doubtful" }, words) : h("span", { className: "blank" }, "blank");
  if (!words) return outcome;
  return h("span", { className: by_meaning ? "by-meaning" : "from-columns", title: by_meaning ? "Found by looking again at the passages nearest in meaning" : "From the columns" }, words);
}

const nameOf = ({ id, name }) => h("button", { type: "button", className: "name", dir: "auto", onclick: () => showDocument(id) }, name);

// Documents

const MOST_ROWS = 200;

function showTable() {
  const { columns, documents, unreadable } = table;
  const wanted = $("filter").value.trim().toLowerCase();
  const matching = documents.filter(({ name, cells }) => !wanted || [name, ...Object.values(cells).map((cell) => cell.value ?? "")].join("\n").toLowerCase().includes(wanted));
  $("table").replaceChildren(
    h("thead", {}, h("tr", {}, h("th", {}, "document"), columns.map((column) => h("th", { title: column.question }, column.name)))),
    h("tbody", {}, matching.slice(0, MOST_ROWS).map((row) => h("tr", {}, h("th", { scope: "row" }, nameOf(row)), columns.map((column) => h("td", { dir: "auto" }, cell(row.cells[column.name])))))));
  if (matching.length > MOST_ROWS) $("table").append(h("caption", {}, `Showing ${MOST_ROWS} of ${matching.length}. Filter to find the others, or download the table.`));
  $("filter").hidden = documents.length < 8;
  $("legend").hidden = !documents.length || !columns.length;
  $("unreadable").replaceChildren(...(unreadable.length ? [h("p", {}, `${count(unreadable.length, "file")} could not be read:`),
    h("ul", {}, unreadable.map((file) => h("li", {}, `${file.name}: ${file.reason}. `, h("button", { type: "button", className: "link", onclick: () => remove(file.id) }, "Remove"))))] : []));
  if (!documents.length) $("table").replaceChildren(h("caption", {}, "There are no documents yet. Add files with the buttons above, or drop them on this page."));
}
$("filter").addEventListener("input", showTable);

function cell(content) {
  if (!content) return h("span", { className: "unread" }, "not read");
  if (content.value != null) return content.value;
  return content.doubtful != null ? h("span", { className: "doubtful", title: content.note }, content.doubtful) : h("span", { className: "blank", title: "The document does not say" }, "blank");
}

function showDocument(id) {
  const row = table.documents.find((document) => document.id === id);
  if (!row) return alert("This document is not in the app any more.");
  $("document-name").textContent = row.name;
  $("document-cells").replaceChildren(...table.columns.flatMap((column) => {
    const content = row.cells[column.name];
    return [h("dt", {}, `${column.name}: ${column.question}`), h("dd", { dir: "auto" }, h("span", { className: "value" }, cell(content)),
      content?.doubtful != null && h("p", {}, `Counts as blank: ${content.note}.`), content?.quote && h("q", {}, content.quote))];
  }));
  const text = $("document-text");
  text.open = false;
  text.querySelector("pre").textContent = "";
  text.ontoggle = async () => {
    if (text.open) text.querySelector("pre").textContent = await api(`documents/${id}/text`).then((reply) => reply.text, (error) => error.message);
  };
  $("remove-document").onclick = () => confirm(`Remove ${row.name} from the app?`) && remove(id).then(() => $("document").close());
  $("document").showModal();
}

const remove = (id) => api(`documents/${id}`, "DELETE").catch((error) => alert(error.message)).then(refresh);

/** `items` are { file, name }, where the name can start with folders. */
async function add(items) {
  const clutter = /(^|\/)(\.|~\$|thumbs\.db$|desktop\.ini$)/i; // hidden files and what Windows puts in folders
  const visible = items.filter(({ name }) => !clutter.test(name));
  const refused = [];
  try {
    for (let start = 0; start < visible.length; start += 40) {
      const form = new FormData();
      for (const { file, name } of visible.slice(start, start + 40)) form.append("files", file, name);
      refused.push(...(await api("documents", "POST", form)).refused);
      refresh();
    }
  } catch (error) {
    alert(error.message);
  }
  if (refused.length) alert(`The app cannot read these kinds of files, so ${count(refused.length, "file")} ${refused.length === 1 ? "was" : "were"} not added:\n\n${refused.slice(0, 15).join("\n")}${refused.length > 15 ? "\n..." : ""}`);
  if (refused.length < visible.length) location.hash = "/documents";
  refresh();
}

for (const [buttons, input] of [[".add-files", $("files")], [".add-folder", $("folder")]]) {
  for (const button of document.querySelectorAll(buttons)) button.addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    add([...input.files].map((file) => ({ file, name: file.webkitRelativePath || file.name })));
    input.value = "";
  });
}

const hasFiles = (event) => event.dataTransfer?.types.includes("Files");
addEventListener("dragover", (event) => {
  if (!hasFiles(event)) return;
  event.preventDefault();
  document.body.classList.add("dropping");
});
addEventListener("dragleave", (event) => event.relatedTarget || document.body.classList.remove("dropping"));
addEventListener("drop", async (event) => {
  if (!hasFiles(event)) return;
  event.preventDefault();
  document.body.classList.remove("dropping");
  const entries = [...event.dataTransfer.items].map((item) => item.webkitGetAsEntry()).filter(Boolean);
  add((await Promise.all(entries.map(filesIn))).flat());
});

async function filesIn(entry) {
  if (entry.isFile) return [{ file: await new Promise((resolve, reject) => entry.file(resolve, reject)), name: entry.fullPath.slice(1) }];
  const reader = entry.createReader();
  const found = [];
  for (;;) {
    const some = await new Promise((resolve, reject) => reader.readEntries(resolve, reject)); // gives 100 at a time
    if (!some.length) return found;
    for (const child of some) found.push(...(await filesIn(child)));
  }
}

// Columns

const TYPES = {
  text: "a name or short label",
  number: "a number",
  date: "a date",
  yes_no: "yes or no",
  choice: "one of a fixed list",
  list: "several names",
  description: "a sentence in free words",
};
let columnsChanged = false;

function showColumns() {
  $("column-list").replaceChildren(...(table.columns.length ? table.columns : [{}]).map(columnEditor));
}

function columnEditor({ name = "", type = "text", question = "", options = [] } = {}) {
  const choices = h("label", { className: "options", hidden: type !== "choice" }, "Options, separated by commas", h("input", { name: "options", value: options.join(", "), autocomplete: "off" }));
  const editor = h("div", { className: "column" },
    h("label", {}, "Name", h("input", { name: "name", value: name, placeholder: "downtime_hours", autocomplete: "off", spellcheck: false,
      onchange: ({ target }) => (target.value = target.value.trim().toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^[_0-9]+|_+$/g, "")) })),
    h("label", {}, "Holds", h("select", { name: "type", onchange: ({ target }) => (choices.hidden = target.value !== "choice") },
      Object.entries(TYPES).map(([value, label]) => h("option", { value, selected: value === type }, label)))),
    h("label", { className: "question" }, "Question", h("textarea", { name: "question", rows: 1, dir: "auto", value: question, placeholder: "For how many hours was the equipment out of operation?" })),
    h("button", { type: "button", "aria-label": "Remove this column", title: "Remove this column", onclick: () => { editor.remove(); changed(); } }, "Remove"),
    choices);
  return editor;
}

function changed() {
  columnsChanged = true;
  $("columns-message").textContent = "Not saved yet.";
  $("columns-message").className = "";
}
$("columns-form").addEventListener("input", changed);
$("add-column").addEventListener("click", () => {
  const editor = columnEditor();
  $("column-list").append(editor);
  editor.querySelector("input").focus();
});
$("columns-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const columns = [...$("column-list").children].map((editor) => {
    const value = (name) => editor.querySelector(`[name=${name}]`).value.trim();
    const options = value("type") === "choice" ? value("options").split(/[,،]/).map((option) => option.trim()).filter(Boolean) : [];
    return { name: value("name"), type: value("type"), question: value("question"), options };
  }).filter((column) => column.name || column.question);
  const message = $("columns-message");
  try {
    await api("columns", "PUT", columns);
    columnsChanged = false;
    message.className = "";
    message.textContent = "Saved.";
    await refresh();
  } catch (error) {
    message.className = "problem";
    message.textContent = `Not saved: ${error.message}.`;
  }
});
addEventListener("beforeunload", (event) => columnsChanged && event.preventDefault());

// Connection

for (const id of ["model", "setup"]) $(id).addEventListener("click", () => $("connection").showModal());
$("connection-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  document.activeElement.blur();
  await api("connection", "PUT", { address: $("address").value, model: $("model-choice").value }).catch((error) => alert(error.message));
  refresh();
});

addEventListener("hashchange", () => {
  showPage();
  startTyping();
  showChat().catch(refresh); // which says what is wrong, and tries again
});
showSide(false);
showColumns();
refresh().then(startTyping);

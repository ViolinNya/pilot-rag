"use strict";

const csrf = document.querySelector("#csrf").value;
const uploadForm = document.querySelector("#upload-form");
const input = document.querySelector("#files");
const uploadButton = document.querySelector("#upload-button");
const fileSelection = document.querySelector("#file-selection");
const notice = document.querySelector("#admin-status");
const connectionForm = document.querySelector("#connection-form");
const connectionResult = document.querySelector("#connection-result");
const inviteForm = document.querySelector("#invite-form");
const inviteButton = document.querySelector("#invite-button");
const documents = document.querySelector("#document-list");
const invites = document.querySelector("#invite-list");
const demo = document.querySelector("#demo-result");
const shareResult = document.querySelector("#share-result");
const shareURL = document.querySelector("#share-url");
let creatingInvite = false;
let refreshTimer;

function showNotice(message, error = false) {
  notice.textContent = message;
  notice.classList.toggle("error", error);
  notice.hidden = !message;
}

function updateSelection() {
  const files = Array.from(input.files);
  const total = files.reduce((sum, file) => sum + file.size, 0);
  const tooLarge = files.some(file => !file.size || file.size > 12 * 1024 * 1024);
  const wrongType = files.some(file => !/\.(pdf|md|markdown)$/i.test(file.name));
  const invalid = files.length > 10 || total >= 24 * 1024 * 1024 - 65536 || tooLarge || wrongType;
  uploadButton.disabled = !files.length || invalid;
  fileSelection.classList.toggle("error-text", invalid);
  fileSelection.textContent = invalid
    ? "Choose up to 10 PDF or Markdown files, under 24 MiB combined and up to 12 MiB each."
    : files.map(file => file.name).join(", ");
}

input.addEventListener("change", updateSelection);
for (const name of ["dragover", "dragleave", "drop"]) {
  uploadForm.addEventListener(name, event => {
    event.preventDefault();
    uploadForm.classList.toggle("dragging", name === "dragover");
    if (name === "drop" && event.dataTransfer?.files.length) {
      input.files = event.dataTransfer.files;
      updateSelection();
    }
  });
}
uploadForm.addEventListener("submit", () => {
  uploadButton.disabled = true;
  uploadButton.textContent = "Uploading…";
});

async function request(url, options) {
  const response = await fetch(url, options);
  const result = await response.json();
  if (!response.ok) {
    throw new Error(typeof result.detail === "string" ? result.detail : "The request failed. Please retry.");
  }
  return result;
}

connectionForm.addEventListener("submit", async event => {
  event.preventDefault();
  const button = connectionForm.querySelector("button");
  const rows = [
    ["Chat", "chat", document.querySelector("#chat-connection")],
    ["Embeddings", "embeddings", document.querySelector("#embedding-connection")],
  ];
  button.disabled = true;
  button.textContent = "Testing…";
  connectionResult.hidden = true;
  showNotice("");
  try {
    const result = await request(connectionForm.action, {method: "POST", body: new FormData(connectionForm)});
    for (const [label, key, row] of rows) {
      const state = result[key].ok ? "connected" : "check failed";
      row.textContent = `${label} ${state}. ${result[key].message}`;
      row.classList.toggle("error-text", !result[key].ok);
    }
    connectionResult.hidden = false;
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    button.textContent = "Test connection";
    button.disabled = false;
  }
});

function setInviteButton() {
  inviteButton.disabled = creatingInvite || !documents.querySelector('[data-status="ready"]');
}

function updateFragment(container, markup) {
  if (container.dataset.markup !== markup) {
    container.innerHTML = markup;
    container.dataset.markup = markup;
  }
}

async function refreshLists() {
  clearTimeout(refreshTimer);
  const status = await request("/admin/status");
  updateFragment(documents, status.documents);
  updateFragment(invites, status.invites);
  updateFragment(demo, status.demo);
  setInviteButton();
  if (status.pending) {
    refreshTimer = setTimeout(poll, 1200);
  }
}

async function poll() {
  try {
    await refreshLists();
  } catch (error) {
    showNotice(error.message, true);
    refreshTimer = setTimeout(poll, 3000);
  }
}

inviteForm.addEventListener("submit", async event => {
  event.preventDefault();
  creatingInvite = true;
  setInviteButton();
  showNotice("");
  try {
    const data = await request(inviteForm.action, {method: "POST", body: new FormData(inviteForm)});
    shareURL.value = data.url;
    shareResult.dataset.inviteId = data.id;
    shareResult.hidden = false;
    shareURL.focus();
    await refreshLists();
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    creatingInvite = false;
    setInviteButton();
  }
});

document.querySelector("#copy-link").addEventListener("click", async event => {
  const button = event.currentTarget;
  try {
    await navigator.clipboard.writeText(shareURL.value);
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = "Copy"; }, 1600);
  } catch {
    shareURL.select();
  }
});

document.addEventListener("click", async event => {
  const button = event.target.closest("button[data-action]");
  if (!button || (button.dataset.confirm && !window.confirm(button.dataset.confirm))) {
    return;
  }
  button.disabled = true;
  showNotice("");
  try {
    await request(button.dataset.action, {method: "POST", body: new URLSearchParams({csrf})});
    if (button.dataset.action === "/admin/invites/" + shareResult.dataset.inviteId + "/revoke") {
      shareResult.hidden = true;
      shareURL.value = "";
      delete shareResult.dataset.inviteId;
    }
    await refreshLists();
  } catch (error) {
    showNotice(error.message, true);
  } finally {
    button.disabled = false;
  }
});

if (documents.querySelector('[data-status="queued"], [data-status="indexing"]')) {
  refreshTimer = setTimeout(poll, 650);
}

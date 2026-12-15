"use strict";

const conversation = document.querySelector("#conversation");
const form = document.querySelector("#chat-form");
const field = document.querySelector("#question");
const button = document.querySelector("#send");
const errorMessage = document.querySelector("#chat-error");
let previousQuestion = "";
let sending = false;

function element(tag, className = "", text = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function showReply(message, reply) {
  message.replaceChildren(element("p", "reply-text", reply.answer || "I couldn't find an answer in the uploaded documents."));
  if (!reply.citations.length) {
    return;
  }
  const references = element("div", "reference-list", "References");
  const citations = element("div", "citations");
  reply.citations.forEach((source, index) => {
    const number = String(index + 1);
    const details = element("details", "citation");
    details.open = index === 0;
    const summary = element("summary");
    summary.append(element("span", "citation-number", number), element("strong", "break", source.name));
    const location = source.page ? "Page " + source.page : source.section;
    if (location) {
      summary.append(element("span", "muted citation-location", location));
    }
    const excerpt = element("blockquote", "excerpt", source.content);
    const link = element("a", "source-link", "Open source");
    link.href = "/source/" + encodeURIComponent(source.id);
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    details.append(summary, excerpt, link);
    citations.append(details);
    const chip = element("button", "reference", number);
    chip.type = "button";
    chip.setAttribute("aria-label", "Show reference " + number + " from " + source.name);
    chip.addEventListener("click", () => {
      details.open = true;
      details.scrollIntoView({block: "nearest"});
      summary.focus({preventScroll: true});
    });
    references.append(chip);
  });
  message.append(references);
  message.after(citations);
}

field.addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    form.requestSubmit();
  }
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (sending || button.disabled) {
    return;
  }
  const question = field.value.trim();
  if (!question) {
    return;
  }
  sending = true;
  button.disabled = true;
  button.textContent = "Sending…";
  errorMessage.hidden = true;
  field.value = "";
  const asked = element("p", "message question", question);
  const waiting = element("div", "message response", "Searching the documents…");
  conversation.append(asked, waiting);
  asked.scrollIntoView({block: "nearest"});
  try {
    const response = await fetch("/chat/question", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        question,
        previous_question: previousQuestion,
        preview: form.dataset.preview === "true",
      }),
    });
    const reply = await response.json();
    if (!response.ok) {
      if (response.status === 403 || response.status === 429) {
        field.disabled = true;
      }
      throw new Error(typeof reply.detail === "string" ? reply.detail : "The question could not be sent.");
    }
    showReply(waiting, reply);
    previousQuestion = question;
    if (reply.remaining !== null) {
      document.querySelector("#quota").textContent = reply.remaining + " questions remaining";
      field.disabled = reply.remaining === 0;
    }
  } catch (error) {
    asked.remove();
    waiting.remove();
    if (!field.value) {
      field.value = question;
    }
    errorMessage.textContent = error.message;
    errorMessage.hidden = false;
  } finally {
    sending = false;
    button.textContent = "Send";
    button.disabled = field.disabled;
    if (!field.disabled) {
      field.focus({preventScroll: true});
    }
  }
});

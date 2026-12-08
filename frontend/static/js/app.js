/**
 * A2UI client: SSE stream parser and dynamic component factory.
 *
 * Security: every server-provided string is rendered with textContent, never
 * innerHTML. Log lines and model outputs flow into this UI, so innerHTML would
 * make any log entry containing markup a stored-XSS vector.
 *
 * Protocol: method names mirror backend/streaming/protocol.py.
 */

"use strict";

class MultiAgentDynamicUiEngine {
  /**
   * @param {string} streamApiUrl SSE endpoint.
   * @param {string} terminalId Element ID of the execution-trace container.
   * @param {string} topologyId Element ID of the topology-tracker container.
   */
  constructor(streamApiUrl, terminalId, topologyId) {
    this.streamApiUrl = streamApiUrl;
    this.terminalId = terminalId;
    this.topologyId = topologyId;
    this.eventSource = null;
    this.handlers = {
      onAgentThought: (p) => this.appendTrace(p.author, p.message, "internal-thought-bubble-token"),
      onAgentDelegation: (p) => this.renderDelegation(p.author, p.target, p.message),
      onToolCall: (p) =>
        this.appendTrace(
          p.author,
          `Invoking tool [${p.tool}] with ${JSON.stringify(p.arguments)}`,
          "tool-invocation-bubble-token",
        ),
      onUiComponentDelivery: (p) => this.renderComponent(p.payload),
      onError: (p) => this.appendTrace(p.author, `[${p.phase}] ${p.message}`, "error-bubble-token"),
      onRunComplete: (p) => this.complete(p.status),
    };
  }

  /** Opens a stream, closing any previous one so runs never interleave. */
  start(prompt, sessionId) {
    this.close();
    const url = `${this.streamApiUrl}?prompt=${encodeURIComponent(prompt)}` +
      `&session_id=${encodeURIComponent(sessionId)}`;
    this.eventSource = new EventSource(url);
    this.eventSource.onmessage = (event) => {
      let frame;
      try {
        frame = JSON.parse(event.data);
      } catch (err) {
        console.error("Discarding malformed stream frame:", err);
        return;
      }
      this.dispatch(frame);
    };
    this.eventSource.onerror = () => {
      // Reached only if the stream drops before onRunComplete.
      this.appendTrace("Client", "Connection to the orchestrator was lost.", "error-bubble-token");
      this.close();
    };
  }

  close() {
    if (this.eventSource) {
      this.eventSource.close();
      this.eventSource = null;
    }
  }

  dispatch(frame) {
    const handler = frame && this.handlers[frame.method];
    if (!handler) {
      console.warn(`Unhandled frame method: ${frame && frame.method}`);
      return;
    }
    handler(frame.params || {});
  }

  complete(status) {
    this.appendTrace("Forensic_Orchestrator_Agent", `Run ${status}.`, "internal-thought-bubble-token");
    this.close();
  }

  appendTrace(author, message, cssClass) {
    const row = el("div", `base-terminal-bubble-layout ${cssClass}`);
    row.append(el("strong", "", `${author}: `), el("span", "", message));
    this.appendToTerminal(row);
  }

  renderDelegation(source, target, message) {
    const cardNode = el("div", "active-mesh-topology-card-component");
    const path = el("div", "mesh-vector-trajectory-path");
    path.append(
      el("span", "agent-node", source),
      el("span", "vector-pulse-indicator", " ➔ Routing ➔ "),
      el("span", "agent-node", target),
    );
    cardNode.append(path, el("p", "mesh-execution-context-log-subtext", message));
    document.getElementById(this.topologyId).replaceChildren(cardNode);
  }

  renderComponent(schema) {
    const wrapper = el("div", "runtime-compiled-widget-wrapper-container base-terminal-bubble-layout");
    wrapper.append(buildComponent(schema));
    this.appendToTerminal(wrapper);
  }

  appendToTerminal(node) {
    const terminal = document.getElementById(this.terminalId);
    terminal.append(node);
    terminal.scrollTop = terminal.scrollHeight;
  }
}

/** Creates an element with an optional class and plain-text content. */
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

/** Dynamic component factory: Tabs, Table and Card. */
function buildComponent(schema) {
  switch (schema && schema.type) {
    case "Tabs":
      return buildTabs(schema);
    case "Table":
      return buildTable(schema);
    case "Card":
      return buildCard(schema);
    default:
      return el("div", "", `Unsupported component type: ${schema && schema.type}`);
  }
}

function buildTabs(schema) {
  const container = el("div", "ui-tabs");
  const nav = el("div", "ui-tabs-navigation-header-bar-layout");
  nav.setAttribute("role", "tablist");
  const panel = el("div", "ui-tab-panel");
  panel.setAttribute("role", "tabpanel");
  const components = Array.isArray(schema.components) ? schema.components : [];

  const select = (index) => {
    nav.querySelectorAll("button").forEach((button, i) => {
      button.classList.toggle("active", i === index);
      button.setAttribute("aria-selected", String(i === index));
    });
    panel.replaceChildren(buildComponent(components[index]));
  };

  components.forEach((component, index) => {
    const button = el("button", "tab-selection-toggle-control-token", component.title);
    button.type = "button";
    button.setAttribute("role", "tab");
    button.addEventListener("click", () => select(index));
    nav.append(button);
  });
  container.append(nav, panel);
  if (components.length > 0) select(0);
  return container;
}

function buildTable(schema) {
  const tableNode = el("table", "ui-table");
  const head = tableNode.createTHead().insertRow();
  (schema.headers || []).forEach((header) => head.append(el("th", "", header)));
  const body = tableNode.createTBody();
  (schema.rows || []).forEach((row) => {
    const tr = body.insertRow();
    row.forEach((cell) => tr.append(el("td", "", cell)));
  });
  return tableNode;
}

function buildCard(schema) {
  const cardNode = el("div", "ui-card");
  cardNode.append(el("h3", "", schema.title), el("pre", "ui-card-content", schema.content));
  return cardNode;
}

function newSessionId() {
  return `session-${crypto.randomUUID()}`;
}

document.addEventListener("DOMContentLoaded", () => {
  const engine = new MultiAgentDynamicUiEngine("/api/chat/stream", "chat-terminal-id", "topology-panel-id");
  const startButton = document.getElementById("start-btn");
  startButton.addEventListener("click", () => {
    document.getElementById("chat-terminal-id").replaceChildren();
    // The run intent is supplied by the active profile (rendered into data-prompt).
    engine.start(startButton.dataset.prompt || "Run benchmark scenario", newSessionId());
  });
});

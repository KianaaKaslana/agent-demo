"use strict";

const { createApp, computed, nextTick, onMounted, ref } = Vue;
const markdown = window.markdownit({ breaks: true, html: false });
markdown.disable("image");
markdown.renderer.rules.table_open = () => '<div class="table-wrap"><table>';
markdown.renderer.rules.table_close = () => "</table></div>";
markdown.renderer.rules.link_open = (tokens, index, options, env, renderer) => {
  tokens[index].attrSet("target", "_blank");
  tokens[index].attrSet("rel", "noopener noreferrer");
  return renderer.renderToken(tokens, index, options);
};

const ChatMessage = {
  template: "#chat-message",
  props: { message: Object, canReuse: Boolean },
  emits: ["reuse"],
  setup(props) {
    return { html: computed(() => markdown.render(props.message.content || "")) };
  },
};

async function request(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const detail = typeof body.detail === "string" ? body.detail : "请求失败";
    const error = new Error(detail + "（" + response.status + "）");
    error.status = response.status;
    throw error;
  }
  return response;
}

async function json(url, payload) {
  const options = payload === undefined ? undefined : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
  return (await request(url, options)).json();
}

async function readEvents(response, onEvent) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error("流式连接提前断开，请重试");
      buffer += value;
      for (let end = buffer.indexOf("\n\n"); end >= 0; end = buffer.indexOf("\n\n")) {
        const lines = buffer.slice(0, end).split("\n");
        buffer = buffer.slice(end + 2);
        const event = lines.find(line => line.startsWith("event: "))?.slice(7);
        const data = lines.find(line => line.startsWith("data: "))?.slice(6);
        if (event && data !== undefined) onEvent(event, JSON.parse(data));
        if (event === "done") return;
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

const number = new Intl.NumberFormat("zh-CN");
const size = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 });
const formatNumber = value => number.format(value);
const formatSize = bytes => bytes < 1024 ? formatNumber(bytes) + " B" : size.format(bytes / 1024) + " KiB";

function formatUsage(usage) {
  if (!usage.calls) return "—";
  if (!usage.reported) return "中转站未返回";
  return formatNumber(usage.prompt + usage.completion) + " Token" +
    (usage.reported < usage.calls ? "（部分）" : "");
}

function tokenDetails(usage) {
  if (!usage.reported) return formatUsage(usage);
  return "输入 " + formatNumber(usage.prompt) + " · 输出 " + formatNumber(usage.completion) +
    " · 有用量数据的模型调用 " + usage.reported + "/" + usage.calls;
}

createApp({
  components: { ChatMessage },
  setup() {
    const sessions = ref([]);
    const sessionId = ref("");
    const title = ref("新对话");
    const messages = ref([]);
    const metrics = ref(null);
    const draft = ref("");
    const error = ref("");
    const pending = ref(false);
    const working = ref(false);
    const phase = ref("");
    const historyOpen = ref(false);
    const imageEnabled = ref(false);
    const imageSearchEnabled = ref(false);
    const imageMode = ref(false);
    const attachments = ref([]);
    const imagePicker = ref(null);
    const chatInput = ref(null);
    const chatLog = ref(null);
    const locked = computed(() => pending.value || working.value);

    function scrollToEnd(force = false) {
      const log = chatLog.value;
      if (!log || (!force && log.scrollHeight - log.scrollTop - log.clientHeight > 100)) return;
      nextTick(() => { log.scrollTop = log.scrollHeight; });
    }

    function clearAttachments() {
      for (const item of attachments.value) {
        if (item.file) URL.revokeObjectURL(item.url);
      }
      attachments.value = [];
    }

    async function loadSession(id, clearDraft = true) {
      const session = await json("/api/sessions/" + encodeURIComponent(id));
      if (clearDraft) {
        draft.value = "";
        imageMode.value = false;
        clearAttachments();
      }
      sessionId.value = session.session_id;
      title.value = session.title;
      messages.value = session.messages;
      metrics.value = session.metrics;
      historyOpen.value = false;
      const url = new URL(location.href);
      url.searchParams.set("session_id", sessionId.value);
      history.replaceState(null, "", url);
      scrollToEnd(true);
    }

    async function loadList() {
      sessions.value = await json("/api/sessions");
    }

    async function navigate(action) {
      if (locked.value) return;
      working.value = true;
      error.value = "";
      try {
        await action();
      } catch (failure) {
        error.value = failure.message;
      } finally {
        working.value = false;
      }
    }

    async function createSession() {
      const session = await json("/api/sessions", {});
      await loadSession(session.session_id);
      await loadList();
    }

    const newSession = () => navigate(createSession);
    const openSession = id => navigate(() => loadSession(id));
    const resetSession = () => {
      if (!confirm("清空当前对话的消息和用量记录？")) return;
      return navigate(async () => {
        await json("/api/sessions/reset", { session_id: sessionId.value });
        await loadSession(sessionId.value);
        await loadList();
      });
    };

    onMounted(() => navigate(async () => {
      const [health] = await Promise.all([json("/api/health"), loadList()]);
      imageEnabled.value = health.image_enabled === true;
      imageSearchEnabled.value = health.image_search_enabled === true;
      const requestedId = new URL(location.href).searchParams.get("session_id");
      const id = requestedId || sessions.value[0]?.session_id;
      if (!id) return createSession();
      try {
        await loadSession(id);
      } catch (failure) {
        if (failure.status !== 404) throw failure;
        if (sessions.value.length) await loadSession(sessions.value[0].session_id);
        else await createSession();
      }
    }));

    function addFiles(event) {
      error.value = "";
      for (const file of event.target.files) {
        if (attachments.value.length >= 4) {
          error.value = "每条消息最多添加 4 张参考图";
          break;
        }
        if (file.size > 10 * 1024 * 1024) {
          error.value = file.name + " 超过 10 MB";
          continue;
        }
        attachments.value.push({ file, name: file.name, url: URL.createObjectURL(file) });
      }
      event.target.value = "";
      chatInput.value?.focus();
    }

    function removeAttachment(index) {
      const [item] = attachments.value.splice(index, 1);
      if (item.file) URL.revokeObjectURL(item.url);
    }

    function reuseImage(image) {
      if (attachments.value.some(item => item.saved?.id === image.id)) return;
      if (attachments.value.length >= 4) {
        error.value = "每条消息最多添加 4 张参考图";
        return;
      }
      error.value = "";
      attachments.value.push({ saved: image, name: "对话中的参考图", url: image.url });
      chatInput.value?.focus();
    }

    function pickPrompt(prompt, generateImage = false) {
      draft.value = prompt;
      imageMode.value = generateImage;
      chatInput.value?.focus();
    }

    function onKeyDown(event) {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        send();
      }
    }

    async function send() {
      const input = draft.value.trim();
      if (!input || locked.value || !sessionId.value) return;
      pending.value = true;
      error.value = "";
      phase.value = attachments.value.some(item => !item.saved) ? "upload" : "thinking";
      const previousLength = messages.value.length;
      let finished = false;
      let followOutput = true;
      try {
        const images = [];
        for (const item of attachments.value) {
          if (!item.saved) {
            const response = await request("/api/sessions/" + sessionId.value + "/images", {
              method: "POST", body: item.file,
            });
            item.saved = await response.json();
          }
          images.push(item.saved);
        }

        messages.value.push({ role: "user", content: input, images });
        messages.value.push({ role: "assistant", content: "", images: [] });
        draft.value = "";
        const reply = messages.value[messages.value.length - 1];
        phase.value = "thinking";
        scrollToEnd(true);

        const response = await request("/api/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            session_id: sessionId.value, message: input, image_ids: images.map(image => image.id),
            image_mode: imageMode.value,
          }),
        });
        await readEvents(response, (event, payload) => {
          if (event === "token") {
            phase.value = "";
            reply.content += payload;
          } else if (event === "status") {
            phase.value = payload;
          } else if (event === "metrics") {
            metrics.value = payload;
          } else if (event === "image") {
            reply.images.push(payload);
          } else if (event === "done") {
            reply.content = payload;
            finished = true;
          } else if (event === "error") {
            throw new Error(payload);
          }
          scrollToEnd();
        });
        clearAttachments();
        imageMode.value = false;
        const session = await json("/api/sessions/" + sessionId.value);
        title.value = session.title;
        reply.references = session.messages[session.messages.length - 1]?.references || [];
        await loadList();
      } catch (failure) {
        if (!finished) {
          messages.value.splice(previousLength);
          if (!draft.value) draft.value = input;
          followOutput = false;
        }
        error.value = failure.message;
      } finally {
        pending.value = false;
        phase.value = "";
        if (followOutput) scrollToEnd();
      }
    }

    return {
      sessions, sessionId, title, messages, metrics, draft, error, pending, phase,
      historyOpen, imageEnabled, imageSearchEnabled, imageMode, attachments, imagePicker, chatInput, chatLog, locked,
      newSession, openSession, resetSession, addFiles, removeAttachment, reuseImage,
      pickPrompt, onKeyDown, send, formatNumber, formatSize, formatUsage, tokenDetails,
    };
  },
}).mount("#app");

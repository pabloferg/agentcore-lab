// NEW in P10: voice calls. The 🎙️ button opens a WebSocket to this page's server (/api/voice), which passes
// messages to the agent and back. Up: 50 ms pieces of your microphone as 16 kHz 16-bit PCM in base64.
// Down: the spoken answer (same format), captions, and what the agent is looking up. Everything shown on the
// page is set as text (textContent), never as HTML.
const RATE = 16000;
const call = { socket: null, context: null, stream: null, node: null, playAt: 0, playing: [] };

function toBase64(buffer) {
  let text = "";
  const bytes = new Uint8Array(buffer);
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(text);
}

function play(base64) {
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0));
  const samples = new Int16Array(bytes.buffer, 0, Math.floor(bytes.length / 2));
  if (!samples.length) return;
  const audio = call.context.createBuffer(1, samples.length, RATE);
  const channel = audio.getChannelData(0);
  for (let i = 0; i < samples.length; i++) channel[i] = samples[i] / 0x8000;
  const source = call.context.createBufferSource();
  source.buffer = audio;
  source.connect(call.context.destination);
  call.playAt = Math.max(call.playAt, call.context.currentTime + 0.05); // play pieces back to back
  source.start(call.playAt);
  call.playAt += audio.duration;
  call.playing.push(source);
  source.onended = () => { call.playing = call.playing.filter((s) => s !== source); };
}

function stopPlaying() { // you spoke over the agent: drop what's still queued
  for (const source of call.playing) { try { source.stop(); } catch (_) { /* already stopped */ } }
  call.playing = [];
  call.playAt = 0;
}

function caption(role, text) {
  $("empty").hidden = true;
  const message = div(`message ${role}`);
  if (role === "user") message.append(div("bubble", `🎙️ ${text}`));
  else { const body = div("body"); body.append(div("text", text)); message.append(body); }
  $("messages").append(message);
  scrollDown();
}

function voiceNote(text) {
  const note = div("voice-note", text);
  $("messages").append(note);
  scrollDown();
}

function voiceStatus(text, live) {
  $("talk").textContent = live ? "■" : "🎙️";
  $("talk").title = live ? "End the call" : "Talk to the agent (voice)";
  $("talk").classList.toggle("live", live);
  $("voice-status").textContent = text;
}

async function startCall() {
  try {
    call.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (_) {
    voiceNote("The microphone isn't available: allow it for this page and try again.");
    return;
  }
  call.context = new AudioContext({ sampleRate: RATE });
  await call.context.audioWorklet.addModule("/static/mic-worklet.js");
  call.node = new AudioWorkletNode(call.context, "mic-chunks");
  // Fixed after the first v4 test: the port must have a listener from the start. Without one it HOLDS every
  // chunk, and when "ready" came they all went up at once, so the agent's speed check ended the call.
  // Chunks from before "ready" are dropped (nobody was listening yet), never saved up.
  let listening = false;
  call.node.port.onmessage = (e) => {
    if (listening && call.socket && call.socket.readyState === WebSocket.OPEN) call.socket.send(JSON.stringify({ audio: toBase64(e.data) }));
  };
  call.context.createMediaStreamSource(call.stream).connect(call.node);
  call.socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/voice`);
  voiceStatus("Connecting…", true);
  call.socket.onopen = () => voiceStatus("Connecting to the agent… (a few seconds)", true);
  function listen() { // NEW in v4: the microphone goes up only once the agent says its voice model is ready
    voiceStatus("Listening: just talk, and pause when you're done; it answers out loud. Press ■ to hang up.", true);
    listening = true;
  }
  call.socket.onmessage = (e) => {
    let event;
    try { event = JSON.parse(e.data); } catch (_) { return; }
    if (event.ready === true) listen();
    else if (typeof event.audio === "string") play(event.audio);
    else if (event.said) caption(event.said.role === "user" ? "user" : "assistant", String(event.said.text || ""));
    else if (event.interrupted) stopPlaying();
    else if (Array.isArray(event.tool)) voiceNote(`🔎 Using ${event.tool.map(String).join(", ")}…`);
    else if (event.docs) { const r = new Reply(); r.addSources(event.docs); r.clearThinking(); $("messages").append(r.node); scrollDown(); }
    else if (event.signedOut) showSignIn("expired");
    else if (typeof event.ended === "string") voiceNote(`📞 ${event.ended}`);
  };
  let opened = false;
  call.socket.addEventListener("open", () => { opened = true; });
  call.socket.onclose = () => {
    if (!opened) voiceNote("The call couldn't start. Sign in again and retry.");
    endCall();
  };
}

function endCall() {
  if (call.socket && call.socket.readyState <= WebSocket.OPEN) call.socket.close();
  if (call.stream) call.stream.getTracks().forEach((t) => t.stop());
  if (call.context) call.context.close();
  Object.assign(call, { socket: null, context: null, stream: null, node: null, playAt: 0, playing: [] });
  voiceStatus("", false);
}

document.addEventListener("DOMContentLoaded", () => {
  $("talk").addEventListener("click", () => (call.socket ? endCall() : startCall()));
});

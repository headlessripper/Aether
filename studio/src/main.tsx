import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App";
import { VoiceWidget } from "./voice/overlay";

// The same page serves Studio's main window and the floating voice widget (window label "voice").
const label = (window as any).__TAURI_INTERNALS__?.metadata?.currentWindow?.label;
const voice = label === "voice" || location.hash === "#voice";
if (voice) document.documentElement.classList.add("vo-window");

createRoot(document.getElementById("root")!).render(
  <StrictMode>{voice ? <VoiceWidget /> : <App />}</StrictMode>,
);

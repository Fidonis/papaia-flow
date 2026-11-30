import "./papaia/fonts.css";
import "./papaia/tokens.css";
import "./papaia/base.css";
import "./papaia/layout.css";
import "./papaia/components.css";
import "@xyflow/react/dist/style.css";
import "./styles.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { applyTheme, initialTheme } from "./prefs";

applyTheme(initialTheme());

const root = document.getElementById("root");
if (!root) throw new Error("root element missing");
createRoot(root).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

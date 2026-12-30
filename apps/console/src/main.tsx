import "./console.css";
import "./run.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { pageLanguage } from "./i18n";
import { keepMenusInView } from "./menus";

// Menus stay in the window on every page, also on flow-api's help page, which
// loads this script without a mount point. The kit shell names the appearance
// button by the appearance it turns on, also while the page follows the system.
keepMenusInView();

// flow-api renders the kit frame; the console mounts into its place in main.
const mount = document.getElementById("flow-console");
if (mount !== null) {
  createRoot(mount).render(
    <StrictMode>
      <App lang={pageLanguage()} />
    </StrictMode>,
  );
}

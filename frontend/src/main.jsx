import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App.jsx";
import { ErrorBoundary } from "./components/ErrorBoundary.jsx";
import { ShareView } from "./components/ShareView.jsx";
import "./index.css";

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <ErrorBoundary>
      {window.location.pathname.startsWith("/share/") ? <ShareView /> : <App />}
    </ErrorBoundary>
  </React.StrictMode>
);

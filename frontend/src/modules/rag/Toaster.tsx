import { useSyncExternalStore } from "react";
import { dismissToast, readToast, subscribeToast } from "./toast";
import "./saved.css";

export function Toaster() {
  const toast = useSyncExternalStore(subscribeToast, readToast);
  return (
    <div className="toast-region" role="status" aria-live="polite">
      {toast ? (
        <div className="toast" key={toast.id}>
          <span>{toast.message}</span>
          {toast.undo ? (
            <button type="button" onClick={() => { const undo = toast.undo!; dismissToast(); undo(); }}>Undo</button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

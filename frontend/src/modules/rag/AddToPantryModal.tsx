import { useState } from "react";
import { createPortal } from "react-dom";

export function AddToPantryModal({
  ingredientName,
  onConfirm,
  onCancel,
  busy,
}: {
  ingredientName: string;
  onConfirm: (quantity: string | null) => Promise<void>;
  onCancel: () => void;
  busy: boolean;
}) {
  const [quantity, setQuantity] = useState("");

  async function handleConfirm() {
    await onConfirm(quantity.trim() || null);
    onCancel();
  }

  const content = (
    <div className="modal-overlay" onClick={onCancel}>
      <div className="modal-content" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h3>Add to pantry</h3>
          <button
            type="button"
            className="text-btn"
            onClick={onCancel}
            disabled={busy}
            aria-label="Close"
          >
            ✕
          </button>
        </div>

        <p>Add <strong>{ingredientName}</strong> to your pantry?</p>

        <label className="modal-field">
          Quantity (optional)
          <input
            type="text"
            value={quantity}
            onChange={(e) => setQuantity(e.target.value)}
            placeholder="e.g., 2 lbs, 1 cup"
            disabled={busy}
          />
          <span className="field-hint">How much do you have?</span>
        </label>

        <div className="modal-actions">
          <button
            type="button"
            className="text-btn"
            onClick={onCancel}
            disabled={busy}
          >
            Cancel
          </button>
          <button
            type="button"
            className="primary-btn"
            onClick={() => void handleConfirm()}
            disabled={busy}
          >
            {busy ? "Adding…" : "Add to pantry"}
          </button>
        </div>
      </div>
    </div>
  );

  return createPortal(content, document.body);
}

"use client";

import { useId, useRef } from "react";
import type { ReactNode, RefObject } from "react";

import useDialog from "./useDialog";
import { card } from "../styles";

// Dialog frame: backdrop, card, heading and keyboard behaviour (useDialog).
// While `saving`, Escape and a backdrop click do nothing. `maxWidth` is the
// drawn width of the card, padding and border included. A tall card scrolls
// inside itself so its buttons stay reachable on a phone.
export default function Modal({
  title,
  onClose,
  saving = false,
  maxWidth = 546,
  padding = 32,
  initialFocus,
  children,
}: {
  title: ReactNode;
  onClose: () => void;
  saving?: boolean;
  maxWidth?: number;
  padding?: number;
  initialFocus?: RefObject<HTMLElement>;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const close = saving ? null : onClose;
  useDialog(ref, close, initialFocus);

  return (
    <div
      ref={ref}
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(15,17,21,0.72)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 100,
      }}
      onClick={close ?? undefined}
    >
      <div
        style={{
          ...card,
          maxWidth,
          width: "100%",
          padding,
          margin: 0,
          maxHeight: "calc(100dvh - 32px)",
          overflowY: "auto",
          boxSizing: "border-box",
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <h2 id={titleId} style={{ fontSize: 20, fontWeight: 600, margin: "0 0 16px" }}>
          {title}
        </h2>
        {children}
      </div>
    </div>
  );
}

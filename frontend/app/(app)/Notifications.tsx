"use client";

import { useCallback, useEffect, useMemo, useState, type CSSProperties } from "react";
import { useApi } from "@/lib/api-client";

type NotificationItem = {
  id: string;
  kind: string;
  payload: Record<string, unknown>;
  created_at: string;
  read_at: string | null;
};

type NotificationsResponse = {
  items: NotificationItem[];
  next_cursor: string | null;
};

const buttonStyle: CSSProperties = {
  display: "inline-flex",
  position: "relative",
  alignItems: "center",
  justifyContent: "center",
  width: 40,
  height: 40,
  border: "1px solid #242424",
  borderRadius: 6,
  background: "#000",
  color: "#fff",
  cursor: "pointer",
};

const panelStyle: CSSProperties = {
  position: "absolute",
  top: "calc(100% + 10px)",
  right: 0,
  zIndex: 20,
  width: "min(420px, calc(100vw - 36px))",
  maxHeight: "min(560px, calc(100vh - 100px))",
  overflowY: "auto",
  border: "1px solid #303030",
  borderRadius: 8,
  background: "#0b0b0b",
  boxShadow: "0 14px 36px rgb(0 0 0 / 55%)",
};

const itemStyle: CSSProperties = {
  display: "flex",
  flexDirection: "column",
  gap: 8,
  width: "100%",
  border: 0,
  borderBottom: "1px solid #242424",
  background: "transparent",
  color: "#fff",
  padding: 16,
  textAlign: "left",
};

function readableKind(kind: string): string {
  return kind.replace(/_/g, " ");
}

function readablePayload(payload: Record<string, unknown>): string {
  const entries = Object.entries(payload);
  if (entries.length === 0) return "No additional details.";

  return entries
    .map(([key, value]) => {
      let rendered: string;
      if (value === null) rendered = "—";
      else if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
        rendered = String(value);
      } else {
        rendered = JSON.stringify(value) ?? "—";
      }
      return `${key.replace(/_/g, " ")}: ${rendered}`;
    })
    .join(" · ");
}

function readableDate(value: string): string {
  return new Intl.DateTimeFormat("en-US", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

export function Notifications() {
  const api = useApi();
  const [notifications, setNotifications] = useState<NotificationItem[]>([]);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(true);
  const [markingId, setMarkingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    const load = async (showLoading: boolean) => {
      if (showLoading) setLoading(true);
      try {
        const response = await api.fetch<NotificationsResponse>("/notifications");
        if (cancelled) return;
        setNotifications(response.items);
        setError(null);
      } catch {
        if (cancelled) return;
        setError("Unable to load notifications. Try again shortly.");
      } finally {
        if (!cancelled && showLoading) setLoading(false);
      }
    };

    void load(true);
    const interval = window.setInterval(() => void load(false), 30_000);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, [api]);

  const markRead = useCallback(
    async (notificationId: string) => {
      const target = notifications.find((notification) => notification.id === notificationId);
      if (!target || target.read_at !== null) return;

      setMarkingId(notificationId);
      setError(null);
      try {
        const response = await api.fetch<{ id: string; read_at: string }>(
          `/notifications/${notificationId}/read`,
          { method: "POST" },
        );
        setNotifications((current) =>
          current.map((notification) =>
            notification.id === notificationId ? { ...notification, read_at: response.read_at } : notification,
          ),
        );
      } catch {
        setError("Unable to mark notification read. Try again shortly.");
      } finally {
        setMarkingId(null);
      }
    },
    [api, notifications],
  );

  const unreadCount = notifications.filter((notification) => notification.read_at === null).length;
  const orderedNotifications = useMemo(
    () => [...notifications].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at)),
    [notifications],
  );

  return (
    <div style={{ position: "relative" }}>
      <button
        type="button"
        style={buttonStyle}
        aria-label={`Notifications${unreadCount > 0 ? `, ${unreadCount} unread` : ""}`}
        aria-expanded={open}
        data-testid="notifications-bell"
        onClick={() => setOpen((current) => !current)}
      >
        <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9" />
          <path d="M10 21h4" />
        </svg>
        <span
          data-testid="notifications-unread-count"
          aria-label={`${unreadCount} unread notifications`}
          style={{
            position: "absolute",
            top: -5,
            right: -5,
            minWidth: 19,
            height: 19,
            border: "2px solid #000",
            borderRadius: 999,
            background: "#ef4444",
            color: "#fff",
            padding: "0 4px",
            fontSize: 11,
            fontWeight: 700,
            lineHeight: "15px",
            textAlign: "center",
            visibility: unreadCount > 0 ? "visible" : "hidden",
          }}
        >
          {unreadCount}
        </span>
      </button>

      {open && (
        <section data-testid="notifications-panel" role="dialog" aria-label="Notifications" style={panelStyle}>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "16px 16px 12px" }}>
            <h2 style={{ margin: 0, fontSize: 16 }}>Notifications</h2>
            <span style={{ color: "#a4a4a4", fontSize: 12 }}>{unreadCount} unread</span>
          </div>
          {error && <p role="alert" style={{ margin: "0 16px 12px", color: "#fca5a5", fontSize: 13 }}>{error}</p>}
          {loading ? (
            <p style={{ margin: "0 16px 16px", color: "#a4a4a4" }}>Loading notifications…</p>
          ) : orderedNotifications.length === 0 ? (
            <p data-testid="notifications-empty" style={{ margin: "0 16px 16px", color: "#a4a4a4" }}>
              You&apos;re all caught up.
            </p>
          ) : (
            <ul style={{ listStyle: "none", margin: 0, padding: 0 }}>
              {orderedNotifications.map((notification) => {
                const unread = notification.read_at === null;
                return (
                  <li
                    key={notification.id}
                    data-testid={`notification-${notification.id}`}
                    data-read={String(!unread)}
                    role="button"
                    tabIndex={0}
                    style={{
                      ...itemStyle,
                      background: unread ? "#171717" : "transparent",
                      opacity: unread ? 1 : 0.72,
                      cursor: unread ? "pointer" : "default",
                    }}
                    onClick={() => void markRead(notification.id)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        void markRead(notification.id);
                      }
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
                      <strong style={{ fontSize: 14, textTransform: "capitalize" }}>{readableKind(notification.kind)}</strong>
                      <time dateTime={notification.created_at} style={{ color: "#a4a4a4", fontSize: 12, whiteSpace: "nowrap" }}>
                        {readableDate(notification.created_at)}
                      </time>
                    </div>
                    <span style={{ color: unread ? "#fff" : "#a4a4a4", fontSize: 13 }}>{readablePayload(notification.payload)}</span>
                    {unread && (
                      <button
                        type="button"
                        disabled={markingId === notification.id}
                        onClick={(event) => {
                          event.stopPropagation();
                          void markRead(notification.id);
                        }}
                        style={{ alignSelf: "flex-start", border: 0, background: "transparent", color: "#93c5fd", cursor: "pointer", padding: 0, fontSize: 12 }}
                      >
                        {markingId === notification.id ? "Marking read…" : "Mark read"}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      )}
    </div>
  );
}

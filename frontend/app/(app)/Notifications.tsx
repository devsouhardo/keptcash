"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { useApi } from "@/lib/api-client";
import styles from "./Notifications.module.css";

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
    <div className={styles.root}>
      <button
        type="button"
        className={styles.bell}
        aria-label={`Notifications${unreadCount > 0 ? `, ${unreadCount} unread` : ""}`}
        aria-expanded={open}
        data-testid="notifications-bell"
        onClick={() => setOpen((current) => !current)}
      >
        <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6">
          <path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9" />
          <path d="M10 21h4" />
        </svg>
        <span
          className={styles.badge}
          data-testid="notifications-unread-count"
          aria-label={`${unreadCount} unread notifications`}
          style={{ visibility: unreadCount > 0 ? "visible" : "hidden" }}
        >
          {unreadCount}
        </span>
      </button>

      {open && (
        <section className={styles.panel} data-testid="notifications-panel" role="dialog" aria-label="Notifications">
          <div className={styles.head}>
            <h2>Notifications</h2>
            <span className="faint">{unreadCount} unread</span>
          </div>
          {error && (
            <p role="alert" className={styles.error}>
              {error}
            </p>
          )}
          {loading ? (
            <p className={styles.note}>Loading notifications…</p>
          ) : orderedNotifications.length === 0 ? (
            <p data-testid="notifications-empty" className={styles.note}>
              You&apos;re all caught up.
            </p>
          ) : (
            <ul className={styles.list}>
              {orderedNotifications.map((notification) => {
                const unread = notification.read_at === null;
                return (
                  <li
                    key={notification.id}
                    className={styles.item}
                    data-testid={`notification-${notification.id}`}
                    data-read={String(!unread)}
                    role="button"
                    tabIndex={0}
                    onClick={() => void markRead(notification.id)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        void markRead(notification.id);
                      }
                    }}
                  >
                    <div className={styles.itemHead}>
                      <strong>{readableKind(notification.kind)}</strong>
                      <time dateTime={notification.created_at} className="faint">
                        {readableDate(notification.created_at)}
                      </time>
                    </div>
                    <span className={styles.payload}>{readablePayload(notification.payload)}</span>
                    {unread && (
                      <button
                        type="button"
                        className={styles.markRead}
                        disabled={markingId === notification.id}
                        onClick={(event) => {
                          event.stopPropagation();
                          void markRead(notification.id);
                        }}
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

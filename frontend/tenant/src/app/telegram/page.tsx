"use client";

import React, { useCallback, useEffect, useState } from "react";
import { RchApiError, apiRequest } from "@/lib/api";
import { getActiveRole, isAdminRole } from "@/lib/rbac";
import {
  AlertBanner,
  Button,
  LoadingState,
  PageHeader,
  SectionCard,
  StatusBadge,
} from "@/components/ui";

interface TelegramIntegration {
  id: string | null;
  organization_id: string;
  configured: boolean;
  has_bot_token: boolean;
  token_masked: string | null;
  bot_id: string | null;
  bot_username: string | null;
  bot_first_name: string | null;
  chat_id: string | null;
  chat_type: string | null;
  chat_title: string | null;
  chat_verification_code: string | null;
  chat_verified_at: string | null;
  status: string;
  is_enabled: boolean;
  notification_preferences: Record<string, boolean>;
  last_successful_notification_at: string | null;
  last_error: string | null;
  webhook_url: string | null;
  webhook_secret_once: string | null;
  updated_at: string | null;
}

interface DiscoveredChat {
  chat_id: string;
  chat_type: string;
  title: string;
  username: string | null;
  matched_verification_code: boolean;
}

interface AccountLinkStatus {
  linked: boolean;
  verification_code?: string | null;
  expires_at?: string | null;
  telegram_user_id?: string | null;
  telegram_username?: string | null;
  verified_at?: string | null;
  bot_username?: string | null;
}

const PREF_LABELS: Array<{ key: string; label: string }> = [
  { key: "connection_events", label: "Connection established or failed" },
  { key: "sync_events", label: "Synchronization succeeded or failed" },
  { key: "inventory_shortage", label: "Inventory shortage detected" },
  { key: "procurement_approval", label: "Procurement approval required (inline Approve/Reject)" },
  { key: "workflow_conflict", label: "Workflow conflict or exception" },
  { key: "workflow_completed", label: "Workflow action completed" },
];

export default function TelegramByobPage() {
  const role = getActiveRole();
  const isAdmin = isAdminRole(role);

  const [integration, setIntegration] = useState<TelegramIntegration | null>(null);
  const [accountLink, setAccountLink] = useState<AccountLinkStatus | null>(null);
  const [discoveredChats, setDiscoveredChats] = useState<DiscoveredChat[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [webhookSecretOnce, setWebhookSecretOnce] = useState<string | null>(null);

  const [botToken, setBotToken] = useState("");
  const [manualChatId, setManualChatId] = useState("");
  const [savingBot, setSavingBot] = useState(false);
  const [discoveringChats, setDiscoveringChats] = useState(false);
  const [connectingChat, setConnectingChat] = useState(false);
  const [sendingTest, setSendingTest] = useState(false);
  const [savingPrefs, setSavingPrefs] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [generatingLink, setGeneratingLink] = useState(false);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [intData, linkData] = await Promise.all([
        apiRequest<TelegramIntegration>("/api/v1/telegram/integration"),
        apiRequest<AccountLinkStatus>("/api/v1/telegram/account-link"),
      ]);
      setIntegration(intData);
      setAccountLink(linkData);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to load Telegram integration.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  async function handleConnectBot(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setNotice(null);
    setSavingBot(true);
    try {
      const res = await apiRequest<TelegramIntegration>("/api/v1/telegram/bot/connect", {
        method: "POST",
        body: JSON.stringify({ bot_token: botToken.trim() }),
      });
      setBotToken(""); // Never retain token in frontend state
      setIntegration(res);
      if (res.webhook_secret_once) {
        setWebhookSecretOnce(res.webhook_secret_once);
      }
      setNotice(`Verified and connected bot @${res.bot_username || res.bot_id}.`);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to verify bot token.");
    } finally {
      setSavingBot(false);
    }
  }

  async function handleDiscoverChats() {
    setError(null);
    setNotice(null);
    setDiscoveringChats(true);
    try {
      const chats = await apiRequest<DiscoveredChat[]>("/api/v1/telegram/chat/discover", {
        method: "POST",
      });
      setDiscoveredChats(chats);
      if (chats.length === 0) {
        setNotice("No recent chats found yet. Send a message or /verify code to your bot first.");
      }
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to discover chats.");
    } finally {
      setDiscoveringChats(false);
    }
  }

  async function handleConnectChat(chatId: string, chatType?: string, chatTitle?: string) {
    setError(null);
    setNotice(null);
    setConnectingChat(true);
    try {
      const res = await apiRequest<TelegramIntegration>("/api/v1/telegram/chat/connect", {
        method: "POST",
        body: JSON.stringify({
          chat_id: chatId,
          chat_type: chatType || null,
          chat_title: chatTitle || null,
        }),
      });
      setIntegration(res);
      setManualChatId("");
      setNotice(`Connected destination chat '${res.chat_title || res.chat_id}'.`);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to connect chat.");
    } finally {
      setConnectingChat(false);
    }
  }

  async function handleSendTest() {
    setError(null);
    setNotice(null);
    setSendingTest(true);
    try {
      const res = await apiRequest<{ delivered: boolean; message: string }>(
        "/api/v1/telegram/test",
        { method: "POST" }
      );
      setNotice(res.message);
      await loadAll();
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Test notification failed.");
    } finally {
      setSendingTest(false);
    }
  }

  async function handleToggleEnabled(nextEnabled: boolean) {
    if (!integration) return;
    setError(null);
    setNotice(null);
    setSavingPrefs(true);
    try {
      const res = await apiRequest<TelegramIntegration>("/api/v1/telegram/preferences", {
        method: "PUT",
        body: JSON.stringify({ is_enabled: nextEnabled }),
      });
      setIntegration(res);
      setNotice(nextEnabled ? "Telegram integration activated." : "Telegram integration paused.");
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to update integration status.");
    } finally {
      setSavingPrefs(false);
    }
  }

  async function handleTogglePref(prefKey: string, value: boolean) {
    if (!integration) return;
    setError(null);
    setSavingPrefs(true);
    try {
      const nextPrefs = {
        ...integration.notification_preferences,
        [prefKey]: value,
      };
      const res = await apiRequest<TelegramIntegration>("/api/v1/telegram/preferences", {
        method: "PUT",
        body: JSON.stringify({ notification_preferences: nextPrefs }),
      });
      setIntegration(res);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to update notification preferences.");
    } finally {
      setSavingPrefs(false);
    }
  }

  async function handleDisconnect() {
    setError(null);
    setNotice(null);
    setDisconnecting(true);
    try {
      const res = await apiRequest<TelegramIntegration>("/api/v1/telegram/bot/disconnect", {
        method: "POST",
      });
      setIntegration(res);
      setDiscoveredChats([]);
      setWebhookSecretOnce(null);
      setNotice("Disconnected tenant Telegram bot and cleared stored credentials.");
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to disconnect bot.");
    } finally {
      setDisconnecting(false);
    }
  }

  async function handleGenerateLinkCode() {
    setError(null);
    setGeneratingLink(true);
    try {
      const res = await apiRequest<AccountLinkStatus>("/api/v1/telegram/account-link", {
        method: "POST",
      });
      setAccountLink(res);
    } catch (err) {
      setError(err instanceof RchApiError ? err.message : "Failed to generate link code.");
    } finally {
      setGeneratingLink(false);
    }
  }

  return (
    <div className="stack">
      <PageHeader
        title="Telegram Bot (BYOB)"
        subtitle="Connect your organization's own Telegram bot for tenant-isolated alerts and authorized workflow approvals."
        actions={
          integration && (
            <StatusBadge
              tone={
                integration.status === "active"
                  ? "ok"
                  : integration.configured
                  ? "warn"
                  : "neutral"
              }
            >
              {integration.status}
            </StatusBadge>
          )
        }
      />

      {error && <AlertBanner tone="error" title="Telegram Error" message={error} />}
      {notice && <AlertBanner tone="success" title="Success" message={notice} />}

      {loading ? (
        <LoadingState label="Loading tenant Telegram configuration..." />
      ) : (
        <>
          {!integration?.configured && (
            <AlertBanner
              tone="info"
              title="Not Configured"
              message="This tenant has no Telegram bot configured. Follow the 5-step setup below using @BotFather."
            />
          )}

          {isAdmin && (
            <div className="stack">
              <SectionCard
                title="Step 1 — Create Your Telegram Bot"
                subtitle="Each tenant uses its own independent Telegram bot."
              >
                <div className="stack">
                  <p className="muted">
                    1. Open{" "}
                    <a
                      href="https://t.me/BotFather"
                      target="_blank"
                      rel="noreferrer"
                      className="link"
                    >
                      @BotFather on Telegram
                    </a>{" "}
                    and send <code>/newbot</code>.
                  </p>
                  <p className="muted">
                    2. Choose a name and username for your company&apos;s bot, then copy the HTTP API token.
                  </p>
                </div>
              </SectionCard>

              <SectionCard
                title="Step 2 — Connect & Verify Bot Token"
                subtitle="RCH validates your bot via Telegram getMe and stores the token encrypted."
              >
                <form onSubmit={handleConnectBot} className="stack">
                  {integration?.has_bot_token && (
                    <div className="row" style={{ gap: "1rem", flexWrap: "wrap" }}>
                      <span>
                        <strong>Bot:</strong> @{integration.bot_username || integration.bot_id} ({integration.bot_first_name})
                      </span>
                      <span>
                        <strong>Token:</strong> <span className="mono">{integration.token_masked}</span>
                      </span>
                    </div>
                  )}
                  <div className="field">
                    <label className="label" htmlFor="tg-bot-token">
                      {integration?.has_bot_token ? "Replace Bot Token" : "Bot API Token"}
                    </label>
                    <input
                      id="tg-bot-token"
                      type="password"
                      className="input mono"
                      required
                      placeholder="123456789:ABCdefGHIjklMNOpqrsTUVwxyz"
                      value={botToken}
                      onChange={(e) => setBotToken(e.target.value)}
                    />
                  </div>
                  <div className="row" style={{ gap: "0.75rem" }}>
                    <Button type="submit" disabled={savingBot}>
                      {savingBot ? "Verifying..." : integration?.has_bot_token ? "Rotate Bot Token" : "Verify & Connect Bot"}
                    </Button>
                    {integration?.has_bot_token && (
                      <Button
                        type="button"
                        variant="danger"
                        disabled={disconnecting}
                        onClick={handleDisconnect}
                      >
                        {disconnecting ? "Disconnecting..." : "Disconnect Bot"}
                      </Button>
                    )}
                  </div>
                </form>
                {webhookSecretOnce && integration?.webhook_url && (
                  <AlertBanner
                    tone="info"
                    title="Webhook Secret (Shown Once)"
                    message={`Webhook URL: ${integration.webhook_url} | X-Telegram-Bot-Api-Secret-Token: ${webhookSecretOnce}`}
                  />
                )}
              </SectionCard>

              <SectionCard
                title="Step 3 — Connect Destination Private or Group Chat"
                subtitle="Start your bot in a private chat or add it to a group, then send the verification code."
              >
                <div className="stack">
                  {integration?.chat_verification_code && (
                    <p>
                      Send <code>/verify {integration.chat_verification_code}</code> in your target private or group chat, then click Discover Recent Chats.
                    </p>
                  )}
                  {integration?.chat_id && (
                    <p>
                      <strong>Connected Chat:</strong> {integration.chat_title || integration.chat_id} ({integration.chat_type}) — <span className="mono">{integration.chat_id}</span>
                    </p>
                  )}
                  <div className="row" style={{ gap: "0.75rem", flexWrap: "wrap" }}>
                    <Button
                      type="button"
                      variant="secondary"
                      disabled={!integration?.has_bot_token || discoveringChats}
                      onClick={handleDiscoverChats}
                    >
                      {discoveringChats ? "Checking..." : "Discover Recent Chats"}
                    </Button>
                  </div>
                  {discoveredChats.length > 0 && (
                    <div className="stack">
                      {discoveredChats.map((c) => (
                        <div
                          key={c.chat_id}
                          className="row"
                          style={{ justifyContent: "space-between", alignItems: "center" }}
                        >
                          <span>
                            <strong>{c.title}</strong> ({c.chat_type}) <span className="mono">{c.chat_id}</span>
                            {c.matched_verification_code ? " — Verified Code Matched" : ""}
                          </span>
                          <Button
                            type="button"
                            disabled={connectingChat}
                            onClick={() => handleConnectChat(c.chat_id, c.chat_type, c.title)}
                          >
                            Select Chat
                          </Button>
                        </div>
                      ))}
                    </div>
                  )}
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      handleConnectChat(manualChatId);
                    }}
                    className="row"
                    style={{ gap: "0.75rem", alignItems: "flex-end" }}
                  >
                    <div className="field" style={{ flex: 1 }}>
                      <label className="label" htmlFor="tg-chat-id">Or Enter Chat ID Directly</label>
                      <input
                        id="tg-chat-id"
                        className="input mono"
                        placeholder="-1001234567890 or 123456789"
                        value={manualChatId}
                        onChange={(e) => setManualChatId(e.target.value)}
                      />
                    </div>
                    <Button type="submit" disabled={!integration?.has_bot_token || !manualChatId.trim() || connectingChat}>
                      Verify & Connect Chat
                    </Button>
                  </form>
                </div>
              </SectionCard>

              <SectionCard
                title="Step 4 — Send Test Notification"
                subtitle="Verify end-to-end delivery through your tenant's bot."
              >
                <div className="row" style={{ gap: "1rem", alignItems: "center", flexWrap: "wrap" }}>
                  <Button
                    type="button"
                    disabled={!integration?.has_bot_token || !integration?.chat_id || sendingTest}
                    onClick={handleSendTest}
                  >
                    {sendingTest ? "Sending..." : "Send Test Notification"}
                  </Button>
                  {integration?.last_successful_notification_at && (
                    <span className="muted">
                      Last delivered: {new Date(integration.last_successful_notification_at).toLocaleString()}
                    </span>
                  )}
                  {integration?.last_error && (
                    <span className="text-danger">Last error: {integration.last_error}</span>
                  )}
                </div>
              </SectionCard>

              <SectionCard
                title="Step 5 — Activate & Notification Preferences"
                subtitle="Choose which tenant events trigger notifications through your bot."
              >
                <div className="stack">
                  <div className="row" style={{ gap: "0.75rem", alignItems: "center" }}>
                    <Button
                      type="button"
                      disabled={!integration?.chat_id || savingPrefs}
                      onClick={() => handleToggleEnabled(!integration?.is_enabled)}
                    >
                      {integration?.is_enabled ? "Disable Integration" : "Activate Integration"}
                    </Button>
                    <span className="muted">
                      Current state: <strong>{integration?.is_enabled ? "Enabled" : "Disabled"}</strong>
                    </span>
                  </div>
                  <div className="stack">
                    {PREF_LABELS.map((item) => (
                      <label key={item.key} className="row" style={{ gap: "0.5rem", alignItems: "center" }}>
                        <input
                          type="checkbox"
                          checked={integration?.notification_preferences?.[item.key] ?? true}
                          disabled={!integration?.has_bot_token || savingPrefs}
                          onChange={(e) => handleTogglePref(item.key, e.target.checked)}
                        />
                        <span>{item.label}</span>
                      </label>
                    ))}
                  </div>
                </div>
              </SectionCard>
            </div>
          )}

          <SectionCard
            title="Link Your RCH User Account for Approvals"
            subtitle="Required before your Telegram user can press Approve or Reject on procurement workflows."
          >
            <div className="stack">
              {accountLink?.linked ? (
                <AlertBanner
                  tone="success"
                  title="Telegram Account Linked"
                  message={`Linked to @${accountLink.telegram_username || accountLink.telegram_user_id} (ID: ${accountLink.telegram_user_id}).`}
                />
              ) : (
                <>
                  <p className="muted">
                    Generate a 15-minute linking code and send <code>/link &lt;code&gt;</code> to{" "}
                    {accountLink?.bot_username ? `@${accountLink.bot_username}` : "your tenant's Telegram bot"}.
                  </p>
                  {accountLink?.verification_code && (
                    <AlertBanner
                      tone="info"
                      title="Active Link Code"
                      message={`Send: /link ${accountLink.verification_code}`}
                    />
                  )}
                </>
              )}
              <div>
                <Button type="button" variant="secondary" disabled={generatingLink} onClick={handleGenerateLinkCode}>
                  {generatingLink ? "Generating..." : accountLink?.linked ? "Re-link Telegram Account" : "Generate Link Code"}
                </Button>
              </div>
            </div>
          </SectionCard>
        </>
      )}
    </div>
  );
}

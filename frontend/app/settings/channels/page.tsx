"use client";
import { apiFetch } from "../../../lib/api";

import { useCallback, useEffect, useState } from "react";
import type { CSSProperties } from "react";
import { CheckCircle2, CircleAlert, Plug, RefreshCw, Save, Trash2 } from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
const CHANNELS = [
  { id: "whatsapp", label: "WhatsApp", provider: "" },
  { id: "telegram", label: "Telegram", provider: "" },
  { id: "email", label: "Email", provider: "resend" },
  { id: "sms", label: "SMS", provider: "" },
] as const;
type Channel = typeof CHANNELS[number]["id"];
type ProviderRow = { channel: Channel; provider: string; enabled: boolean; credential_configured: boolean; updated_at?: string };
type Draft = { provider: string; credential_ref: string; enabled: boolean };

export default function CampaignProviderSettingsPage() {
  const [token, setToken] = useState("");
  const [items, setItems] = useState<ProviderRow[]>([]);
  const [drafts, setDrafts] = useState<Record<Channel, Draft>>({
    whatsapp: { provider: "", credential_ref: "", enabled: false },
    telegram: { provider: "", credential_ref: "", enabled: false },
    email: { provider: "resend", credential_ref: "", enabled: false },
    sms: { provider: "", credential_ref: "", enabled: false },
  });
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const call = useCallback(async (path: string, options: RequestInit = {}) => {
    const response = await apiFetch(API + path, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        Authorization: "Bearer " + token,
        ...(options.headers || {}),
      },
      cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Request failed (" + response.status + ")");
    return data;
  }, [token]);

  const load = useCallback(async () => {
    const data = await call("/v1/campaign-providers");
    const rows: ProviderRow[] = data.items || [];
    setItems(rows);
    setDrafts(current => {
      const next = { ...current };
      for (const row of rows) {
        next[row.channel] = {
          ...next[row.channel],
          provider: row.provider,
          enabled: row.enabled,
          credential_ref: "",
        };
      }
      return next;
    });
  }, [call]);

  useEffect(() => {
    setToken(localStorage.getItem("vytron_token") || "");
  }, []);

  useEffect(() => {
    if (!token) return;
    setError("");
    load().catch(e => setError(e instanceof Error ? e.message : "Could not load provider settings."));
  }, [token, load]);

  function update(channel: Channel, field: keyof Draft, value: string | boolean) {
    setDrafts(current => ({
      ...current,
      [channel]: { ...current[channel], [field]: value },
    }));
  }

  async function save(channel: Channel) {
    const draft = drafts[channel];
    if (!draft.provider.trim() || !draft.credential_ref.trim()) {
      setError("Enter a provider name and external credential reference before saving.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await call("/v1/campaign-providers/" + channel, {
        method: "PUT",
        body: JSON.stringify({
          provider: draft.provider.trim(),
          credential_ref: draft.credential_ref.trim(),
          enabled: draft.enabled,
        }),
      });
      setNotice(channel === "email" ? "Resend Email settings saved. Configure the tenant environment secret and signed webhook, then enable the sender worker." : channel + " provider settings saved. Outbound dispatch remains blocked until a safe adapter is installed.");
      setDrafts(current => ({
        ...current,
        [channel]: { ...current[channel], credential_ref: "" },
      }));
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save provider settings.");
    } finally {
      setBusy(false);
    }
  }

  async function remove(channel: Channel) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await call("/v1/campaign-providers/" + channel, { method: "DELETE" });
      setItems(current => current.filter(item => item.channel !== channel));
      setDrafts(current => ({
        ...current,
        [channel]: { provider: channel === "email" ? "resend" : "", credential_ref: "", enabled: false },
      }));
      setNotice(channel + " provider configuration removed.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not remove provider settings.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main style={{ maxWidth: 1040, margin: "0 auto", padding: "36px 24px 64px", color: "#172033" }}>
      <header style={{ marginBottom: 28 }}>
        <p style={{ color: "#64748b", fontSize: 12, fontWeight: 700, letterSpacing: "0.12em" }}>WORKSPACE SETTINGS</p>
        <h1 style={{ fontSize: 30, fontWeight: 750, margin: "8px 0" }}>Campaign providers</h1>
        <p style={{ color: "#64748b", maxWidth: 720 }}>
          Configure a provider independently for each channel. Only external secret references are stored;
          raw API keys and passwords must never be pasted into this form.
        </p>
      </header>

      {!token && <div style={noticeStyle}>Sign in as a workspace owner to manage provider settings.</div>}
      {error && <div role="alert" style={{ ...noticeStyle, color: "#b42318", borderColor: "#fecdca" }}><CircleAlert size={16} /> {error}</div>}
      {notice && <div role="status" style={{ ...noticeStyle, color: "#067647", borderColor: "#abefc6" }}><CheckCircle2 size={16} /> {notice}</div>}

      <div style={{ display: "grid", gap: 16 }}>
        {CHANNELS.map(channel => {
          const draft = drafts[channel.id];
          const configured = items.find(item => item.channel === channel.id);
          return (
            <section key={channel.id} style={cardStyle}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                  <div style={iconStyle}><Plug size={19} /></div>
                  <div>
                    <h2 style={{ fontSize: 18, fontWeight: 700, margin: 0 }}>{channel.label}</h2>
                    <p style={{ color: "#64748b", fontSize: 13, margin: "4px 0 0" }}>
                      {configured ? configured.provider + " · " + (configured.enabled ? "Enabled in settings" : "Disabled") : channel.id === "email" ? "Resend Email · Not configured" : "Not configured"}
                    </p>
                  </div>
                </div>
                {configured?.credential_configured && <span style={statusStyle}>Reference stored</span>}
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(220px,1fr))", gap: 14, marginTop: 20 }}>
                <label style={fieldStyle}>Provider name
                  <input value={draft.provider} onChange={e => update(channel.id, "provider", e.target.value)} placeholder={channel.provider || "e.g. provider-name"} style={inputStyle} />
                </label>
                <label style={fieldStyle}>External credential reference
                  <input value={draft.credential_ref} onChange={e => update(channel.id, "credential_ref", e.target.value)} placeholder={"env://<tenant-uuid>/" + (channel.id === "email" ? "RESEND_CONFIG" : "PROVIDER_CONFIG")} style={inputStyle} autoComplete="off" />
                </label>
              </div>

              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", marginTop: 16 }}>
                <label style={{ display: "flex", alignItems: "center", gap: 8, color: "#344054", fontSize: 14 }}>
                  <input type="checkbox" checked={draft.enabled} onChange={e => update(channel.id, "enabled", e.target.checked)} />
                  Enable provider configuration
                </label>
                <div style={{ display: "flex", gap: 8 }}>
                  {configured && <button type="button" disabled={busy} onClick={() => void remove(channel.id)} style={secondaryButton}><Trash2 size={15} /> Remove</button>}
                  <button type="button" disabled={busy || !token} onClick={() => void save(channel.id)} style={primaryButton}><Save size={15} /> Save settings</button>
                </div>
              </div>
            </section>
          );
        })}
      </div>

      <section style={{ ...cardStyle, marginTop: 20, background: "#f8fafc" }}>
        <h2 style={{ fontSize: 16, fontWeight: 700, margin: "0 0 8px" }}>Dispatch safety</h2>
        <p style={{ color: "#475467", fontSize: 14, lineHeight: 1.6, margin: 0 }}>
          Resend Email is the only campaign sender currently implemented with provider-side idempotency.
          Save the tenant-bound reference <code>env://&lt;tenant-uuid&gt;/RESEND_CONFIG</code>, then define the
          corresponding <code>VYTRON_TENANT_SECRET_&lt;TENANT_UUID_WITHOUT_HYPHENS_UPPER&gt;_RESEND_CONFIG</code>
          JSON secret in the backend deployment environment. It must contain <code>api_key</code>,
          <code>from_email</code> and <code>webhook_secret</code>.
          Configure the signed Resend callback and enable the opt-in campaign sender worker before launch.
          WhatsApp, Telegram and SMS remain blocked until provider-specific idempotency and callback adapters exist.
        </p>
        <button type="button" disabled={busy || !token} onClick={() => void load()} style={{ ...secondaryButton, marginTop: 14 }}><RefreshCw size={15} /> Refresh settings</button>
      </section>
    </main>
  );
}

const cardStyle: CSSProperties = { background: "#fff", border: "1px solid #e4e7ec", borderRadius: 14, padding: 20, boxShadow: "0 1px 2px rgba(16,24,40,.04)" };
const iconStyle: CSSProperties = { width: 40, height: 40, display: "grid", placeItems: "center", borderRadius: 10, background: "#f2f4f7", color: "#344054" };
const fieldStyle: CSSProperties = { display: "grid", gap: 7, color: "#344054", fontSize: 13, fontWeight: 600 };
const inputStyle: CSSProperties = { width: "100%", border: "1px solid #d0d5dd", borderRadius: 8, padding: "10px 11px", fontSize: 14, outline: "none", background: "#fff" };
const primaryButton: CSSProperties = { display: "inline-flex", alignItems: "center", gap: 7, border: 0, borderRadius: 8, background: "#155eef", color: "#fff", padding: "9px 13px", fontSize: 13, fontWeight: 650, cursor: "pointer" };
const secondaryButton: CSSProperties = { display: "inline-flex", alignItems: "center", gap: 7, border: "1px solid #d0d5dd", borderRadius: 8, background: "#fff", color: "#344054", padding: "9px 13px", fontSize: 13, fontWeight: 600, cursor: "pointer" };
const statusStyle: CSSProperties = { borderRadius: 999, padding: "5px 9px", background: "#ecfdf3", color: "#067647", fontSize: 12, fontWeight: 650 };
const noticeStyle: CSSProperties = { display: "flex", alignItems: "center", gap: 8, border: "1px solid #e4e7ec", borderRadius: 9, padding: "10px 12px", marginBottom: 14, fontSize: 13, color: "#344054" };

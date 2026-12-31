"use client";
import { apiFetch } from "../../../lib/api";

import { useCallback, useEffect, useState } from "react";
import type { CSSProperties } from "react";
import { CheckCircle2, CircleAlert, Copy, KeyRound, Mail, Plus, RefreshCw, ShieldCheck } from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
type Domain = {
  domain: string;
  status: string;
  verification_status: string;
  verification_record?: { record_type: string; record_name: string; record_value: string } | null;
  created_at?: string | null;
};
type Mailbox = {
  mailbox_id: string;
  email: string;
  domain: string;
  display_name: string;
  quota_bytes: number;
  status: string;
  shared_inbox_sync_enabled?: boolean;
  created_at?: string | null;
};

export default function MailHostingSettingsPage() {
  const [token, setToken] = useState("");
  const [domains, setDomains] = useState<Domain[]>([]);
  const [mailboxes, setMailboxes] = useState<Mailbox[]>([]);
  const [domainName, setDomainName] = useState("");
  const [localPart, setLocalPart] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [mailboxPassword, setMailboxPassword] = useState("");
  const [quotaGiB, setQuotaGiB] = useState("5");
  const [selectedDomain, setSelectedDomain] = useState("");
  const [resetDrafts, setResetDrafts] = useState<Record<string, string>>({});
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
    const [domainData, mailboxData] = await Promise.all([
      call("/v1/mail/domains"),
      call("/v1/mailboxes"),
    ]);
    const nextDomains: Domain[] = domainData.items || [];
    setDomains(nextDomains);
    setMailboxes(mailboxData.items || []);
    setSelectedDomain(current => current || nextDomains.find(x => x.status === "active")?.domain || "");
  }, [call]);

  useEffect(() => {
    setToken(localStorage.getItem("vytron_token") || "");
  }, []);

  useEffect(() => {
    if (!token) return;
    setError("");
    load().catch(e => setError(e instanceof Error ? e.message : "Could not load mail hosting settings."));
  }, [token, load]);

  async function registerDomain(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await call("/v1/mail/domains", {
        method: "POST",
        body: JSON.stringify({ name: domainName }),
      });
      setDomainName("");
      setNotice("Domain reserved. Publish the TXT record below, then verify ownership.");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not register the domain.");
    } finally { setBusy(false); }
  }

  async function verifyDomain(domain: string) {
    setBusy(true); setError(""); setNotice("");
    try {
      await call("/v1/mail/domains/" + encodeURIComponent(domain) + "/verify", { method: "POST" });
      setNotice(domain + " is verified and provisioned in Stalwart.");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Domain verification failed.");
    } finally { setBusy(false); }
  }

  async function createMailbox(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await call("/v1/mailboxes", {
        method: "POST",
        body: JSON.stringify({
          domain: selectedDomain,
          local_part: localPart,
          display_name: displayName,
          password: mailboxPassword,
          quota_bytes: Math.round(Number(quotaGiB) * 1024 * 1024 * 1024),
        }),
      });
      setNotice("Mailbox " + result.email + " created. Shared Inbox sync: " + (result.shared_inbox_sync === "enabled" ? "enabled" : "not enabled") + ". Save its password securely; VYTRON does not store it.");
      setLocalPart(""); setDisplayName(""); setMailboxPassword("");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not provision the mailbox.");
    } finally { setBusy(false); }
  }

  async function enableSharedInbox(mailbox: Mailbox) {
    setBusy(true); setError(""); setNotice("");
    try {
      await call("/v1/mailboxes/" + mailbox.mailbox_id + "/enable-inbox-sync", { method: "POST" });
      setNotice("Shared Inbox synchronization enabled for " + mailbox.email + ".");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not enable shared Inbox synchronization.");
    } finally { setBusy(false); }
  }

  async function resetPassword(mailbox: Mailbox) {
    const password = resetDrafts[mailbox.mailbox_id] || "";
    if (password.length < 12) {
      setError("New mailbox passwords must contain at least 12 characters.");
      return;
    }
    setBusy(true); setError(""); setNotice("");
    try {
      await call("/v1/mailboxes/" + mailbox.mailbox_id + "/password", {
        method: "PUT",
        body: JSON.stringify({ password }),
      });
      setResetDrafts(current => ({ ...current, [mailbox.mailbox_id]: "" }));
      setNotice("Password updated for " + mailbox.email + ".");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not reset the mailbox password.");
    } finally { setBusy(false); }
  }

  async function copyText(value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setNotice("DNS TXT value copied.");
    } catch {
      setError("Clipboard access was blocked. Select and copy the TXT value manually.");
    }
  }

  const activeDomains = domains.filter(domain => domain.status === "active");

  return (
    <main style={{ maxWidth: 1120, margin: "0 auto", padding: "36px 24px 64px", color: "#172033" }}>
      <header style={{ marginBottom: 28 }}>
        <p style={{ color: "#64748b", fontSize: 12, fontWeight: 700, letterSpacing: "0.12em" }}>WORKSPACE SETTINGS</p>
        <h1 style={{ fontSize: 30, fontWeight: 750, margin: "8px 0" }}>Mail hosting</h1>
        <p style={{ color: "#64748b", maxWidth: 760, lineHeight: 1.6 }}>
          Verify domains and provision mailboxes on Stalwart. VYTRON manages tenant ownership;
          Stalwart stores mailbox credentials and messages.
        </p>
      </header>

      {!token && <div style={noticeStyle}>Sign in as a workspace owner to manage mail domains and mailboxes.</div>}
      {error && <div role="alert" style={{ ...noticeStyle, color: "#b42318", borderColor: "#fecdca" }}><CircleAlert size={16} /> {error}</div>}
      {notice && <div role="status" style={{ ...noticeStyle, color: "#067647", borderColor: "#abefc6" }}><CheckCircle2 size={16} /> {notice}</div>}

      <section style={cardStyle}>
        <div style={sectionHeader}>
          <div style={iconStyle}><ShieldCheck size={19} /></div>
          <div>
            <h2 style={headingStyle}>Domain ownership</h2>
            <p style={subheadingStyle}>Add a domain, publish its DNS verification record, then verify it.</p>
          </div>
          <button type="button" disabled={busy || !token} onClick={() => void load()} style={secondaryButton}><RefreshCw size={15} /> Refresh</button>
        </div>
        <form onSubmit={registerDomain} style={formRow}>
          <label style={fieldStyle}>Domain name
            <input value={domainName} onChange={e => setDomainName(e.target.value)} placeholder="example.com" required style={inputStyle} />
          </label>
          <button disabled={busy || !token} type="submit" style={primaryButton}><Plus size={15} /> Add domain</button>
        </form>
        <div style={{ display: "grid", gap: 12, marginTop: 18 }}>
          {domains.length === 0 && <p style={emptyStyle}>No mail domains registered yet.</p>}
          {domains.map(domain => (
            <div key={domain.domain} style={domainRow}>
              <div style={{ minWidth: 0, flex: 1 }}>
                <b style={{ fontSize: 14 }}>{domain.domain}</b>
                <p style={subheadingStyle}>Verification: {domain.verification_status} · Hosting: {domain.status}</p>
                {domain.verification_record && (
                  <div style={dnsBox}>
                    <div><b>TXT host</b><code>{domain.verification_record.record_name}</code></div>
                    <div><b>TXT value</b><code style={{ overflowWrap: "anywhere" }}>{domain.verification_record.record_value}</code></div>
                    <button type="button" style={copyButton} onClick={() => void copyText(domain.verification_record!.record_value)}><Copy size={13} /> Copy TXT value</button>
                  </div>
                )}
              </div>
              {domain.status !== "active" && <button type="button" disabled={busy || !token} onClick={() => void verifyDomain(domain.domain)} style={secondaryButton}>Verify DNS</button>}
              {domain.status === "active" && <span style={activePill}>Active</span>}
            </div>
          ))}
        </div>
      </section>

      <section style={{ ...cardStyle, marginTop: 18 }}>
        <div style={sectionHeader}>
          <div style={iconStyle}><Mail size={19} /></div>
          <div>
            <h2 style={headingStyle}>Create mailbox</h2>
            <p style={subheadingStyle}>Only verified domains are available. New mailboxes receive a default quota of 5 GiB.</p>
          </div>
        </div>
        <form onSubmit={createMailbox}>
          <div style={gridStyle}>
            <label style={fieldStyle}>Verified domain
              <select value={selectedDomain} onChange={e => setSelectedDomain(e.target.value)} required disabled={!activeDomains.length} style={inputStyle}>
                <option value="">Select a verified domain</option>
                {activeDomains.map(domain => <option key={domain.domain} value={domain.domain}>{domain.domain}</option>)}
              </select>
            </label>
            <label style={fieldStyle}>Mailbox address (local part)
              <input value={localPart} onChange={e => setLocalPart(e.target.value)} placeholder="support" required style={inputStyle} />
            </label>
            <label style={fieldStyle}>Display name
              <input value={displayName} onChange={e => setDisplayName(e.target.value)} placeholder="Support Team" required style={inputStyle} />
            </label>
            <label style={fieldStyle}>Initial password
              <input type="password" minLength={12} maxLength={200} autoComplete="new-password" value={mailboxPassword} onChange={e => setMailboxPassword(e.target.value)} placeholder="At least 12 characters" required style={inputStyle} />
            </label>
            <label style={fieldStyle}>Mailbox quota (GiB)
              <input type="number" min="0.001" max="100" step="0.5" value={quotaGiB} onChange={e => setQuotaGiB(e.target.value)} required style={inputStyle} />
            </label>
          </div>
          <button type="submit" disabled={busy || !token || activeDomains.length === 0} style={{ ...primaryButton, marginTop: 16 }}>Create mailbox</button>
        </form>
      </section>

      <section style={{ ...cardStyle, marginTop: 18 }}>
        <div style={sectionHeader}>
          <div style={iconStyle}><KeyRound size={19} /></div>
          <div>
            <h2 style={headingStyle}>Mailboxes</h2>
            <p style={subheadingStyle}>Manage mailboxes belonging to this workspace. Passwords are never displayed or stored by VYTRON.</p>
          </div>
        </div>
        <div style={{ display: "grid", gap: 12, marginTop: 8 }}>
          {mailboxes.length === 0 && <p style={emptyStyle}>No mailboxes provisioned yet.</p>}
          {mailboxes.map(mailbox => (
            <div key={mailbox.mailbox_id} style={mailboxRow}>
              <div style={{ minWidth: 0, flex: 1 }}>
                <b style={{ fontSize: 14 }}>{mailbox.email}</b>
                <p style={subheadingStyle}>{mailbox.display_name} · {(mailbox.quota_bytes / (1024 ** 3)).toFixed(1)} GiB · {mailbox.status}</p>
                <p style={subheadingStyle}>Shared Team Inbox: {mailbox.shared_inbox_sync_enabled ? "Connected" : "Not connected"}</p>
              </div>
              <div style={resetRow}>
                {!mailbox.shared_inbox_sync_enabled && <button type="button" disabled={busy || !token} onClick={() => void enableSharedInbox(mailbox)} style={secondaryButton}>Enable shared Inbox</button>}
                <input aria-label={"New password for " + mailbox.email} type="password" minLength={12} autoComplete="new-password" placeholder="New password (12+ chars)" value={resetDrafts[mailbox.mailbox_id] || ""} onChange={e => setResetDrafts(current => ({ ...current, [mailbox.mailbox_id]: e.target.value }))} style={{ ...inputStyle, minWidth: 210 }} />
                <button type="button" disabled={busy || !token} onClick={() => void resetPassword(mailbox)} style={secondaryButton}>Reset password</button>
              </div>
            </div>
          ))}
        </div>
      </section>

      <p style={{ color: "#667085", fontSize: 12, lineHeight: 1.6, marginTop: 18 }}>
        Domain removal and mailbox deletion are intentionally unavailable to protect mail delivery and stored messages.
        Configure Stalwart DNS, MX, SPF, DKIM, DMARC, TLS and backups before using this for production mail.
      </p>
    </main>
  );
}

const cardStyle: CSSProperties = { background: "#fff", border: "1px solid #e4e7ec", borderRadius: 14, padding: 20, boxShadow: "0 1px 2px rgba(16,24,40,.04)" };
const sectionHeader: CSSProperties = { display: "flex", alignItems: "center", gap: 12, marginBottom: 18, flexWrap: "wrap" as const };
const iconStyle: CSSProperties = { width: 40, height: 40, display: "grid", placeItems: "center", borderRadius: 10, background: "#f2f4f7", color: "#344054" };
const headingStyle: CSSProperties = { fontSize: 18, fontWeight: 700, margin: 0 };
const subheadingStyle: CSSProperties = { color: "#667085", fontSize: 13, margin: "5px 0 0", lineHeight: 1.5 };
const fieldStyle = { display: "grid", gap: 7, color: "#344054", fontSize: 13, fontWeight: 600 } as const;
const inputStyle: CSSProperties = { width: "100%", border: "1px solid #d0d5dd", borderRadius: 8, padding: "10px 11px", fontSize: 14, outline: "none", background: "#fff", color: "#172033" };
const formRow: CSSProperties = { display: "grid", gridTemplateColumns: "minmax(220px,1fr) auto", gap: 12, alignItems: "end" };
const gridStyle: CSSProperties = { display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(220px,1fr))", gap: 14 };
const domainRow: CSSProperties = { border: "1px solid #eaecf0", borderRadius: 10, padding: 14, display: "flex", alignItems: "flex-start", gap: 12, flexWrap: "wrap" as const };
const mailboxRow: CSSProperties = { borderBottom: "1px solid #eaecf0", padding: "12px 0", display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" as const };
const resetRow: CSSProperties = { display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" as const };
const dnsBox: CSSProperties = { background: "#f8fafc", border: "1px solid #eaecf0", borderRadius: 8, padding: 11, marginTop: 10, display: "grid", gap: 7, fontSize: 12, color: "#344054" };
const copyButton: CSSProperties = { display: "inline-flex", alignItems: "center", gap: 5, border: 0, background: "transparent", color: "#475467", padding: "4px 0", cursor: "pointer", fontSize: 12 };
const activePill: CSSProperties = { color: "#067647", background: "#ecfdf3", borderRadius: 99, padding: "5px 10px", fontSize: 12, fontWeight: 650 };
const emptyStyle: CSSProperties = { color: "#98a2b3", fontSize: 13, margin: "10px 0" };
const noticeStyle: CSSProperties = { display: "flex", alignItems: "center", gap: 8, padding: "11px 13px", border: "1px solid #eaecf0", borderRadius: 9, marginBottom: 14, fontSize: 13, background: "#fff" };
const primaryButton: CSSProperties = { display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 7, border: 0, borderRadius: 8, background: "#155eef", color: "#fff", padding: "10px 14px", fontSize: 13, fontWeight: 650, cursor: "pointer", whiteSpace: "nowrap" as const };
const secondaryButton: CSSProperties = { display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 7, border: "1px solid #d0d5dd", borderRadius: 8, background: "#fff", color: "#344054", padding: "9px 12px", fontSize: 12, fontWeight: 600, cursor: "pointer", whiteSpace: "nowrap" as const };

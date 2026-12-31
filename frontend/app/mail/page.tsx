"use client";
import { apiFetch } from "../../lib/api";

import { useCallback, useEffect, useRef, useState } from "react";
import type { CSSProperties, FormEvent } from "react";
import { Archive, ArrowLeft, Check, ChevronDown, Download, Flag, Inbox, LogOut, Mail, MailOpen, Paperclip, PenSquare, Plus, RefreshCw, Search, Send, Star, Trash2, X } from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
type Address = { name?: string; email?: string };
type Folder = { id: string; name: string; role?: string | null; total_emails: number; unread_emails: number };
type Message = { id: string; subject: string; from: Address[]; to: Address[]; preview: string; received_at?: string | null; is_read: boolean; is_flagged: boolean; has_attachment: boolean };
type Attachment = { blob_id: string; name: string; type: string; size: number };
type FullMessage = { id: string; subject: string; from: Address[]; to: Address[]; cc: Address[]; received_at?: string | null; body_text: string; is_read: boolean; is_flagged: boolean; attachments: Attachment[] };

function addressLabel(rows: Address[] | undefined) {
  if (!rows?.length) return "Unknown sender";
  return rows.map(x => x.name ? x.name + " <" + x.email + ">" : x.email).join(", ");
}
function shortDate(value?: string | null) {
  if (!value) return "";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString() === new Date().toLocaleDateString()
    ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString([], { month: "short", day: "numeric" });
}
function bytes(value: number) {
  return value >= 1024 * 1024 ? (value / (1024 * 1024)).toFixed(1) + " MB" : Math.max(1, Math.round(value / 1024)) + " KB";
}

export default function MailPage() {
  const [token, setToken] = useState("");
  const [mailbox, setMailbox] = useState("");
  const [loginEmail, setLoginEmail] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [folders, setFolders] = useState<Folder[]>([]);
  const [folderId, setFolderId] = useState("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [selected, setSelected] = useState<FullMessage | null>(null);
  const [searchText, setSearchText] = useState("");
  const [search, setSearch] = useState("");
  const [compose, setCompose] = useState(false);
  const [to, setTo] = useState("");
  const [cc, setCc] = useState("");
  const [bcc, setBcc] = useState("");
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [busy, setBusy] = useState(false);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [liveSync, setLiveSync] = useState<"connecting" | "connected" | "reconnecting" | "expired">("connecting");
  const folderRef = useRef(folderId);
  const searchRef = useRef(search);
  folderRef.current = folderId;
  searchRef.current = search;

  const call = useCallback(async (path: string, options: RequestInit = {}) => {
    const formBody = typeof FormData !== "undefined" && options.body instanceof FormData;
    const response = await apiFetch(API + path, {
      ...options,
      credentials: "include",
      headers: {
        Authorization: "Bearer " + token,
        ...(formBody ? {} : { "Content-Type": "application/json" }),
        ...(options.headers || {}),
      },
      cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || "Request failed (" + response.status + ")");
    return data;
  }, [token]);

  const loadFolders = useCallback(async () => {
    const data = await call("/v1/mail/folders");
    const rows: Folder[] = data.items || [];
    setFolders(rows);
    setFolderId(current => current || rows.find(x => x.role === "inbox")?.id || rows[0]?.id || "");
  }, [call]);

  const loadMessages = useCallback(async (selectedFolder = folderId, selectedSearch = search) => {
    if (!selectedFolder) return;
    setLoadingMessages(true);
    try {
      const params = new URLSearchParams({ mailbox_id: selectedFolder, limit: "50" });
      if (selectedSearch) params.set("q", selectedSearch);
      const data = await call("/v1/mail/messages?" + params.toString());
      setMessages(data.items || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load messages.");
    } finally {
      setLoadingMessages(false);
    }
  }, [call, folderId, search]);

  const refresh = useCallback(async () => {
    setError("");
    await loadFolders();
    await loadMessages();
  }, [loadFolders, loadMessages]);

  useEffect(() => {
    setToken(localStorage.getItem("vytron_token") || "");
  }, []);

  useEffect(() => {
    if (!token) return;
    call("/v1/mail/session").then(async data => {
      setMailbox(data.email);
      await loadFolders();
    }).catch(() => setMailbox(""));
  }, [token, call, loadFolders]);

  useEffect(() => {
    if (mailbox && folderId) void loadMessages(folderId, search);
  }, [mailbox, folderId, search, loadMessages]);

  useEffect(() => {
    if (!token || !mailbox) return;
    let active = true;
    let stream: EventSource | null = null;

    const connect = async () => {
      try {
        const result = await call("/v1/mail/events-ticket", { method: "POST" });
        if (!active) return;
        stream?.close();
        const source = new EventSource(
          API + "/v1/mail/events?ticket=" + encodeURIComponent(result.ticket),
          { withCredentials: true },
        );
        stream = source;
        source.onopen = () => { if (active) setLiveSync("connected"); };
        const synchronize = async () => {
          if (!active) return;
          try {
            const folderData = await call("/v1/mail/folders");
            if (!active) return;
            setFolders(folderData.items || []);
            const currentFolder = folderRef.current;
            if (currentFolder) {
              const params = new URLSearchParams({ mailbox_id: currentFolder, limit: "50" });
              if (searchRef.current) params.set("q", searchRef.current);
              const messageData = await call("/v1/mail/messages?" + params.toString());
              if (active) setMessages(messageData.items || []);
            }
          } catch (e) {
            if (active) setError(e instanceof Error ? e.message : "Live mailbox refresh failed.");
          }
        };
        source.addEventListener("StateChange", () => { void synchronize(); });
        source.onmessage = () => { void synchronize(); };
        source.addEventListener("auth-error", () => {
          if (active) {
            setLiveSync("expired");
            source.close();
            setMailbox("");
          }
        });
        source.addEventListener("sync-error", () => {
          if (active) setLiveSync("reconnecting");
        });
        source.onerror = () => {
          if (active) setLiveSync("reconnecting");
        };
      } catch {
        if (active) setLiveSync("reconnecting");
      }
    };

    setLiveSync("connecting");
    void connect();
    // Rotate the short-lived URL ticket before it expires. The encrypted
    // mailbox cookie and VYTRON bearer session are still checked server-side.
    const renewal = window.setInterval(() => { void connect(); }, 12 * 60 * 1000);
    return () => {
      active = false;
      window.clearInterval(renewal);
      stream?.close();
    };
  }, [token, mailbox, call]);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await call("/v1/mail/session", {
        method: "POST",
        body: JSON.stringify({ email: loginEmail.trim(), password: loginPassword }),
      });
      setMailbox(result.email);
      setLoginEmail(result.email);
      setLoginPassword("");
      await loadFolders();
      setNotice("Mailbox connected securely.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Mailbox sign-in failed.");
    } finally { setBusy(false); }
  }

  async function signOut() {
    setBusy(true);
    try {
      await call("/v1/mail/session", { method: "DELETE" });
      setMailbox(""); setFolders([]); setMessages([]); setSelected(null); setFolderId("");
      setNotice("Mailbox signed out.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not sign out.");
    } finally { setBusy(false); }
  }

  async function openMessage(message: Message) {
    setError("");
    try {
      const result: FullMessage = await call("/v1/mail/messages/" + encodeURIComponent(message.id));
      setSelected(result);
      if (!result.is_read) {
        await call("/v1/mail/messages/" + encodeURIComponent(message.id) + "/read", { method: "POST" });
        setMessages(current => current.map(x => x.id === message.id ? { ...x, is_read: true } : x));
        setFolders(current => current.map(x => x.id === folderId ? { ...x, unread_emails: Math.max(0, x.unread_emails - 1) } : x));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not open this message.");
    }
  }

  async function setRead(message: FullMessage, read: boolean) {
    try {
      await call("/v1/mail/messages/" + encodeURIComponent(message.id) + (read ? "/read" : "/unread"), { method: "POST" });
      setSelected(current => current ? { ...current, is_read: read } : current);
      setMessages(current => current.map(x => x.id === message.id ? { ...x, is_read: read } : x));
    } catch (e) { setError(e instanceof Error ? e.message : "Message update failed."); }
  }

  async function flagMessage(message: FullMessage) {
    try {
      await call("/v1/mail/messages/" + encodeURIComponent(message.id) + "/flag?flagged=" + String(!message.is_flagged), { method: "POST" });
      setSelected(current => current ? { ...current, is_flagged: !message.is_flagged } : current);
      setMessages(current => current.map(x => x.id === message.id ? { ...x, is_flagged: !message.is_flagged } : x));
    } catch (e) { setError(e instanceof Error ? e.message : "Could not update flag."); }
  }

  async function trashMessage(message: FullMessage) {
    try {
      await call("/v1/mail/messages/" + encodeURIComponent(message.id) + "/trash", { method: "POST" });
      setSelected(null);
      setNotice("Message moved to Trash.");
      await loadMessages();
      await loadFolders();
    } catch (e) { setError(e instanceof Error ? e.message : "Could not move message to Trash."); }
  }

  async function downloadAttachment(message: FullMessage, attachment: Attachment) {
    try {
      const response = await apiFetch(API + "/v1/mail/messages/" + encodeURIComponent(message.id) + "/attachments/" + encodeURIComponent(attachment.blob_id), {
        headers: { Authorization: "Bearer " + token }, credentials: "include", cache: "no-store",
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(data.detail || "Attachment download failed.");
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url; anchor.download = attachment.name;
      document.body.appendChild(anchor); anchor.click(); anchor.remove();
      URL.revokeObjectURL(url);
    } catch (e) { setError(e instanceof Error ? e.message : "Attachment download failed."); }
  }

  async function sendMessage(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true); setError(""); setNotice("");
    const data = new FormData();
    data.set("to", to); data.set("cc", cc); data.set("bcc", bcc);
    data.set("subject", subject); data.set("body", body);
    files.forEach(file => data.append("attachments", file));
    try {
      const result = await call("/v1/mail/send", { method: "POST", body: data });
      setCompose(false); setTo(""); setCc(""); setBcc(""); setSubject(""); setBody(""); setFiles([]);
      setNotice("Message accepted by Stalwart and queued for delivery.");
      if (folderId) await loadMessages(folderId, search);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Message could not be sent.");
    } finally { setBusy(false); }
  }

  function startReply(message: FullMessage) {
    const sender = message.from?.[0]?.email || "";
    setTo(sender);
    setSubject(message.subject.toLowerCase().startsWith("re:") ? message.subject : "Re: " + message.subject);
    setBody("\n\n--- Original message ---\n" + message.body_text);
    setCompose(true);
  }

  const activeFolder = folders.find(x => x.id === folderId);
  const folderName = (role?: string | null) => role === "inbox" ? "Inbox" : role === "sent" ? "Sent" : role === "drafts" ? "Drafts" : role === "trash" ? "Trash" : role === "junk" ? "Junk" : undefined;

  return (
    <main style={pageStyle}>
      <header style={headerStyle}>
        <div>
          <p style={eyebrow}>VYTRON MAIL</p>
          <h1 style={titleStyle}>Mail</h1>
          <p style={muted}>Your Stalwart mailbox, inside VYTRON.</p>
        </div>
        {mailbox && <div style={accountBar}><span style={connectedDot}/><span>{mailbox}</span><button type="button" onClick={() => void refresh()} disabled={busy}><RefreshCw size={15}/></button><button type="button" onClick={() => void signOut()} disabled={busy}><LogOut size={15}/> Sign out</button></div>}
      </header>

      {error && <div role="alert" style={errorStyle}>{error}<button onClick={() => setError("")}><X size={14}/></button></div>}
      {notice && <div role="status" style={noticeStyle}>{notice}<button onClick={() => setNotice("")}><X size={14}/></button></div>}

      {!mailbox ? (
        <section style={loginCard}>
          <div style={loginIcon}><Mail size={25}/></div>
          <h2 style={sectionTitle}>Connect your mailbox</h2>
          <p style={muted}>Sign in with the mailbox address and password provisioned on your workspace's verified mail domain.</p>
          {!token && <p style={warning}>Sign in to VYTRON first. Mail access requires your workspace owner session.</p>}
          <form onSubmit={signIn} style={loginForm}>
            <label style={label}>Mailbox address<input type="email" autoComplete="username" required value={loginEmail} onChange={e => setLoginEmail(e.target.value)} placeholder="you@your-domain.com" style={input}/></label>
            <label style={label}>Mailbox password<input type="password" autoComplete="current-password" required value={loginPassword} onChange={e => setLoginPassword(e.target.value)} placeholder="Mailbox password" style={input}/></label>
            <button type="submit" disabled={busy || !token} style={primary}><Mail size={16}/> {busy ? "Connecting…" : "Connect mailbox"}</button>
          </form>
          <p style={securityNote}>Credentials are not saved in VYTRON. The API holds them only in a short-lived encrypted, HttpOnly session cookie.</p>
        </section>
      ) : (
        <section style={workspace}>
          <aside style={folderPanel}>
            <button type="button" onClick={() => setCompose(true)} style={composeButton}><PenSquare size={16}/> Compose</button>
            <p style={smallHeading}>FOLDERS</p>
            {folders.map(folder => (
              <button key={folder.id} type="button" onClick={() => { setFolderId(folder.id); setSelected(null); }}
                style={{ ...folderButton, ...(folderId === folder.id ? folderButtonActive : {}) }}>
                <span>{folderName(folder.role) || folder.name}</span>
                {folder.unread_emails > 0 && <small style={unreadCount}>{folder.unread_emails}</small>}
              </button>
            ))}
          </aside>

          <section style={listPanel}>
            <div style={listHeader}>
              <div><h2 style={folderTitle}>{folderName(activeFolder?.role) || activeFolder?.name || "Messages"}</h2><p style={mutedSmall}>{activeFolder?.total_emails ?? messages.length} messages</p></div>
              <button type="button" title="Refresh" onClick={() => void refresh()} style={iconButton}><RefreshCw size={15}/></button>
            </div>
            <form onSubmit={e => { e.preventDefault(); setSearch(searchText.trim()); }} style={searchRow}>
              <Search size={15}/><input value={searchText} onChange={e => setSearchText(e.target.value)} placeholder="Search this folder…" style={searchInput}/>
              {search && <button type="button" onClick={() => { setSearch(""); setSearchText(""); }} style={clearSearch}>Clear</button>}
            </form>
            <div style={messageList}>
              {loadingMessages && <p style={empty}>Loading messages…</p>}
              {!loadingMessages && messages.length === 0 && <p style={empty}>No messages in this folder.</p>}
              {messages.map(message => (
                <button type="button" key={message.id} onClick={() => void openMessage(message)}
                  style={{ ...messageCard, ...(selected?.id === message.id ? messageCardActive : {}) }}>
                  <div style={messageTop}>
                    <span style={{ ...sender, fontWeight: message.is_read ? 500 : 750 }}>{addressLabel(message.from)}</span>
                    <time style={time}>{shortDate(message.received_at)}</time>
                  </div>
                  <div style={{ ...subjectLine, fontWeight: message.is_read ? 500 : 750 }}>{message.subject || "(no subject)"}</div>
                  <p style={preview}>{message.preview}</p>
                  <div style={messageBadges}>
                    {message.is_flagged && <Star size={12} fill="#d69a31" color="#d69a31"/>}
                    {message.has_attachment && <Paperclip size={12}/>}
                    {!message.is_read && <span style={unreadDot}/>}
                  </div>
                </button>
              ))}
            </div>
          </section>

          <section style={readerPanel}>
            {!selected ? (
              <div style={readerEmpty}><MailOpen size={34}/><h3>Select a message</h3><p>Choose a message to read it here.</p></div>
            ) : (
              <div style={readerScroll}>
                <div style={readerActions}>
                  <button type="button" onClick={() => void setRead(selected,!selected.is_read)} style={iconButton} title={selected.is_read ? "Mark unread" : "Mark read"}>{selected.is_read ? <Mail size={16}/> : <Check size={16}/>}</button>
                  <button type="button" onClick={() => void flagMessage(selected)} style={iconButton} title="Flag"><Flag size={16} color={selected.is_flagged ? "#d69a31" : "currentColor"}/></button>
                  <button type="button" onClick={() => void trashMessage(selected)} style={iconButton} title="Move to Trash"><Trash2 size={16}/></button>
                  <span style={{ flex: 1 }}/>
                  <button type="button" onClick={() => startReply(selected)} style={secondary}><ArrowLeft size={14}/> Reply</button>
                </div>
                <h2 style={messageTitle}>{selected.subject || "(no subject)"}</h2>
                <div style={senderMeta}>
                  <b>{addressLabel(selected.from)}</b>
                  <span>To: {addressLabel(selected.to)}</span>
                  {selected.cc.length > 0 && <span>Cc: {addressLabel(selected.cc)}</span>}
                  <time>{selected.received_at ? new Date(selected.received_at).toLocaleString() : ""}</time>
                </div>
                <pre style={messageBody}>{selected.body_text || "(This message has no plain-text body.)"}</pre>
                {selected.attachments.length > 0 && <div style={attachments}>
                  <b>Attachments ({selected.attachments.length})</b>
                  {selected.attachments.map(file => <div key={file.blob_id} style={attachmentRow}>
                    <Paperclip size={14}/><span style={{ flex: 1 }}>{file.name} <small style={mutedSmall}>({bytes(file.size)})</small></span>
                    <button type="button" onClick={() => void downloadAttachment(selected,file)} style={downloadButton}><Download size={14}/> Download</button>
                  </div>)}
                </div>}
              </div>
            )}
          </section>
        </section>
      )}

      {compose && <div style={overlay} role="presentation" onMouseDown={e => { if (e.target === e.currentTarget) setCompose(false); }}>
        <form onSubmit={sendMessage} style={composeModal}>
          <div style={composeHeader}><h2 style={sectionTitle}>New message</h2><button type="button" onClick={() => setCompose(false)} style={iconButton}><X size={17}/></button></div>
          <label style={composeLabel}>To<input value={to} onChange={e => setTo(e.target.value)} required placeholder="recipient@example.com" style={composeInput}/></label>
          <label style={composeLabel}>Cc<input value={cc} onChange={e => setCc(e.target.value)} placeholder="Optional, comma-separated" style={composeInput}/></label>
          <label style={composeLabel}>Bcc<input value={bcc} onChange={e => setBcc(e.target.value)} placeholder="Optional, comma-separated" style={composeInput}/></label>
          <label style={composeLabel}>Subject<input value={subject} onChange={e => setSubject(e.target.value)} required maxLength={998} style={composeInput}/></label>
          <textarea value={body} onChange={e => setBody(e.target.value)} required maxLength={200000} placeholder="Write your message…" style={composeBody}/>
          <div style={composeFooter}>
            <label style={attachButton}><Paperclip size={15}/> Attach files<input type="file" multiple onChange={e => setFiles(Array.from(e.target.files || []))} style={{ display: "none" }}/></label>
            <span style={mutedSmall}>{files.length} attachment(s)</span>
            <span style={{ flex: 1 }}/>
            <button type="submit" disabled={busy} style={primary}><Send size={15}/> {busy ? "Sending…" : "Send"}</button>
          </div>
          {files.length > 0 && <div style={fileList}>{files.map((file,i) => <span key={i}>{file.name} ({bytes(file.size)})</span>)}</div>}
          <p style={securityNote}>Attachments are limited to 10 MiB each and 20 MiB combined.</p>
        </form>
      </div>}
    </main>
  );
}

const pageStyle: CSSProperties = { maxWidth: 1500, margin: "0 auto", padding: "28px 28px 48px", color: "#182033" };
const headerStyle: CSSProperties = { display: "flex", justifyContent: "space-between", alignItems: "center", gap: 16, flexWrap: "wrap", marginBottom: 20 };
const eyebrow: CSSProperties = { color: "#667085", fontSize: 11, fontWeight: 750, letterSpacing: "0.14em", margin: "0 0 6px" };
const titleStyle: CSSProperties = { fontSize: 30, fontWeight: 800, margin: 0 };
const muted: CSSProperties = { color: "#667085", fontSize: 13, margin: "6px 0 0", lineHeight: 1.5 };
const mutedSmall: CSSProperties = { color: "#98a2b3", fontSize: 11, margin: "4px 0 0" };
const accountBar: CSSProperties = { display: "flex", alignItems: "center", gap: 10, color: "#475467", fontSize: 13, border: "1px solid #eaecf0", borderRadius: 10, padding: "9px 12px" };
const connectedDot: CSSProperties = { width: 8, height: 8, borderRadius: 99, background: "#12b76a" };
const errorStyle: CSSProperties = { display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, padding: 12, borderRadius: 9, background: "#fef3f2", color: "#b42318", marginBottom: 14 };
const noticeStyle: CSSProperties = { display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, padding: 12, borderRadius: 9, background: "#ecfdf3", color: "#067647", marginBottom: 14 };
const loginCard: CSSProperties = { maxWidth: 500, margin: "8vh auto", background: "#fff", border: "1px solid #eaecf0", borderRadius: 16, padding: 28, boxShadow: "0 8px 30px rgba(16,24,40,.06)" };
const loginIcon: CSSProperties = { width: 48, height: 48, display: "grid", placeItems: "center", borderRadius: 12, color: "#155eef", background: "#eff4ff", marginBottom: 14 };
const sectionTitle: CSSProperties = { fontSize: 18, fontWeight: 750, margin: 0 };
const loginForm: CSSProperties = { display: "grid", gap: 14, marginTop: 22 };
const label: CSSProperties = { display: "grid", gap: 7, color: "#344054", fontSize: 13, fontWeight: 650 };
const input: CSSProperties = { width: "100%", border: "1px solid #d0d5dd", borderRadius: 8, padding: "11px 12px", fontSize: 14, outline: "none", background: "#fff", color: "#101828" };
const primary: CSSProperties = { display: "inline-flex", alignItems: "center", justifyContent: "center", gap: 8, border: 0, borderRadius: 8, background: "#155eef", color: "#fff", padding: "10px 15px", fontSize: 13, fontWeight: 700, cursor: "pointer" };
const secondary: CSSProperties = { display: "inline-flex", alignItems: "center", gap: 7, border: "1px solid #d0d5dd", borderRadius: 8, background: "#fff", color: "#344054", padding: "8px 11px", fontSize: 12, fontWeight: 650, cursor: "pointer" };
const securityNote: CSSProperties = { color: "#98a2b3", fontSize: 11, lineHeight: 1.55, marginTop: 17 };
const warning: CSSProperties = { color: "#b54708", background: "#fffaeb", border: "1px solid #fedf89", borderRadius: 8, padding: 10, fontSize: 12 };
const workspace: CSSProperties = { display: "grid", gridTemplateColumns: "190px minmax(300px,390px) minmax(0,1fr)", minHeight: "70vh", border: "1px solid #eaecf0", borderRadius: 12, overflow: "hidden", background: "#fff", boxShadow: "0 2px 8px rgba(16,24,40,.04)" };
const folderPanel: CSSProperties = { borderRight: "1px solid #eaecf0", padding: 14, background: "#fcfcfd" };
const composeButton: CSSProperties = { ...primary, width: "100%", padding: "12px 10px", marginBottom: 24 };
const smallHeading: CSSProperties = { fontSize: 10, letterSpacing: "0.12em", color: "#98a2b3", fontWeight: 750, margin: "0 0 10px 9px" };
const folderButton: CSSProperties = { width: "100%", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, textAlign: "left", border: 0, background: "transparent", color: "#475467", borderRadius: 7, padding: "10px 9px", fontSize: 13, cursor: "pointer", marginBottom: 3 };
const folderButtonActive: CSSProperties = { background: "#eff4ff", color: "#1849a9", fontWeight: 750 };
const unreadCount: CSSProperties = { background: "#e0eaff", color: "#3538cd", borderRadius: 20, padding: "2px 7px", fontSize: 10, fontWeight: 700 };
const listPanel: CSSProperties = { borderRight: "1px solid #eaecf0", minWidth: 0, display: "flex", flexDirection: "column" };
const listHeader: CSSProperties = { display: "flex", justifyContent: "space-between", alignItems: "center", padding: "17px 16px 12px" };
const folderTitle: CSSProperties = { fontSize: 16, fontWeight: 750, margin: 0 };
const iconButton: CSSProperties = { width: 32, height: 32, display: "inline-grid", placeItems: "center", border: "1px solid #eaecf0", borderRadius: 7, color: "#475467", background: "#fff", cursor: "pointer" };
const searchRow: CSSProperties = { display: "flex", alignItems: "center", gap: 8, margin: "0 12px 8px", padding: "8px 10px", border: "1px solid #eaecf0", borderRadius: 7, color: "#98a2b3" };
const searchInput: CSSProperties = { border: 0, outline: 0, minWidth: 0, flex: 1, fontSize: 12, color: "#344054" };
const clearSearch: CSSProperties = { border: 0, background: "transparent", color: "#155eef", cursor: "pointer", fontSize: 11 };
const messageList: CSSProperties = { overflowY: "auto", maxHeight: "65vh" };
const empty: CSSProperties = { textAlign: "center", color: "#98a2b3", padding: 30, fontSize: 13 };
const messageCard: CSSProperties = { display: "block", width: "100%", textAlign: "left", position: "relative", border: 0, borderTop: "1px solid #f2f4f7", background: "#fff", padding: "13px 15px 17px", cursor: "pointer", color: "#344054" };
const messageCardActive: CSSProperties = { background: "#f5f8ff", boxShadow: "inset 3px 0 #528bff" };
const messageTop: CSSProperties = { display: "flex", alignItems: "center", gap: 8, justifyContent: "space-between" };
const sender: CSSProperties = { fontSize: 12, color: "#344054", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" };
const time: CSSProperties = { color: "#98a2b3", fontSize: 10, whiteSpace: "nowrap" };
const subjectLine: CSSProperties = { fontSize: 12, color: "#101828", marginTop: 7 };
const preview: CSSProperties = { fontSize: 11, color: "#98a2b3", margin: "5px 0 0", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" };
const messageBadges: CSSProperties = { position: "absolute", right: 14, bottom: 8, display: "flex", alignItems: "center", gap: 7, color: "#98a2b3" };
const unreadDot: CSSProperties = { width: 6, height: 6, borderRadius: 99, background: "#2e90fa" };
const readerPanel: CSSProperties = { minWidth: 0, padding: 22 };
const readerEmpty: CSSProperties = { minHeight: 350, height: "100%", display: "flex", alignItems: "center", justifyContent: "center", flexDirection: "column", color: "#98a2b3", gap: 8 };
const readerScroll: CSSProperties = { maxHeight: "70vh", overflowY: "auto" };
const readerActions: CSSProperties = { display: "flex", alignItems: "center", gap: 8, marginBottom: 20 };
const messageTitle: CSSProperties = { fontSize: 21, fontWeight: 750, color: "#101828", lineHeight: 1.35, margin: "0 0 16px" };
const senderMeta: CSSProperties = { display: "grid", gap: 6, padding: "13px 0", borderTop: "1px solid #eaecf0", borderBottom: "1px solid #eaecf0", color: "#667085", fontSize: 12 };
const messageBody: CSSProperties = { whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontFamily: "inherit", fontSize: 13, lineHeight: 1.7, color: "#344054", margin: "20px 0 30px" };
const attachments: CSSProperties = { borderTop: "1px solid #eaecf0", paddingTop: 15, display: "grid", gap: 10, color: "#344054", fontSize: 13 };
const attachmentRow: CSSProperties = { display: "flex", alignItems: "center", gap: 9, padding: 9, border: "1px solid #eaecf0", borderRadius: 8, fontSize: 12 };
const downloadButton: CSSProperties = { display: "inline-flex", alignItems: "center", gap: 5, border: 0, background: "transparent", color: "#155eef", cursor: "pointer", fontSize: 11 };
const overlay: CSSProperties = { position: "fixed", inset: 0, zIndex: 100, background: "rgba(16,24,40,.42)", display: "flex", justifyContent: "center", alignItems: "center", padding: 20 };
const composeModal: CSSProperties = { width: "min(720px,100%)", maxHeight: "92vh", overflowY: "auto", background: "#fff", borderRadius: 13, padding: 20, boxShadow: "0 20px 60px rgba(0,0,0,.2)" };
const composeHeader: CSSProperties = { display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 15 };
const composeLabel: CSSProperties = { display: "grid", gridTemplateColumns: "70px minmax(0,1fr)", alignItems: "center", gap: 8, borderBottom: "1px solid #f2f4f7", padding: "9px 0", fontSize: 12, color: "#667085" };
const composeInput: CSSProperties = { border: 0, outline: 0, minWidth: 0, padding: "6px 0", fontSize: 13, color: "#101828" };
const composeBody: CSSProperties = { width: "100%", minHeight: 220, resize: "vertical", border: 0, outline: 0, padding: "15px 0", fontFamily: "inherit", fontSize: 13, lineHeight: 1.6, color: "#344054" };
const composeFooter: CSSProperties = { display: "flex", alignItems: "center", gap: 12, borderTop: "1px solid #eaecf0", paddingTop: 13 };
const attachButton: CSSProperties = { display: "inline-flex", alignItems: "center", gap: 6, border: "1px solid #d0d5dd", borderRadius: 7, padding: "8px 10px", color: "#344054", fontSize: 12, cursor: "pointer" };
const fileList: CSSProperties = { display: "flex", gap: 7, flexWrap: "wrap", paddingTop: 10, color: "#667085", fontSize: 11 };

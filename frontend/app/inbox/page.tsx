"use client";
import { apiFetch } from "../../lib/api";

import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertCircle, ArrowDown, Check, ChevronRight, CircleUserRound, Filter, Inbox, Loader2, Mail, MessageSquare, RefreshCw, Send, ShieldCheck, Tag, UserRound, Users } from "lucide-react";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
type Conversation = {
  conversation_id: string; channel: string; status: string; priority: string;
  contact_id?: string | null; external_contact_id?: string | null; subject?: string | null;
  last_message_preview?: string | null; updated_at?: string; assignee_id?: string | null;
};
type Message = { message_id: string; direction: string; content: string; message_type: string; delivery_status: string; created_at: string; actor_id?: string | null };
type Contact = {contact_id:string;full_name?:string;email?:string};

const channelName: Record<string,string> = { whatsapp:"WhatsApp", telegram:"Telegram", email:"Email", sms:"SMS", webchat:"Web chat" };
const stamp = (value?: string) => value ? new Date(value).toLocaleString([], { month:"short", day:"numeric", hour:"2-digit", minute:"2-digit" }) : "";

export default function InboxPage() {
  const [items,setItems] = useState<Conversation[]>([]);
  const [contacts,setContacts] = useState<Contact[]>([]);
  const [selected,setSelected] = useState<Conversation|null>(null);
  const [messages,setMessages] = useState<Message[]>([]);
  const [filter,setFilter] = useState("all");
  const [draft,setDraft] = useState("");
  const [loading,setLoading] = useState(true);
  const [sending,setSending] = useState(false);
  const [notice,setNotice] = useState("");
  const [assignee,setAssignee] = useState("");
  const [suggestion,setSuggestion] = useState("");
  const [suggestionId,setSuggestionId] = useState("");
  const [suggestionEventDay,setSuggestionEventDay] = useState("");
  const [suggestionCreatedAt,setSuggestionCreatedAt] = useState("");
  const [suggestionFeedback,setSuggestionFeedback] = useState("");
  const [redactPersonalData,setRedactPersonalData] = useState(true);
  const [useKnowledge,setUseKnowledge] = useState(false);
  const [knowledgeUsed,setKnowledgeUsed] = useState<{document_id:string;title:string}[]>([]);
  const [suggestionRedacted,setSuggestionRedacted] = useState(true);
  const [suggesting,setSuggesting] = useState(false);
  const [aiModels,setAiModels] = useState<string[]>([]);
  const [aiModel,setAiModel] = useState("");
  const [aiCanManage,setAiCanManage] = useState(false);
  const [savingAiModel,setSavingAiModel] = useState(false);
  const [aiStatus,setAiStatus] = useState("Checking local Ollama…");
  const [syncingEmail,setSyncingEmail] = useState(false);
  const token = useCallback(() => typeof window !== "undefined" ? localStorage.getItem("vytron_token") : null, []);
  const headers = useCallback(() => ({ "Content-Type":"application/json", ...(token() ? { Authorization:"Bearer "+token() } : {}) }),[token]);


  useEffect(() => {
    let active = true;
    if (!token()) return () => { active = false; };
    const loadAiConfig = async () => {
      try {
        const [modelsResponse, settingsResponse, healthResponse] = await Promise.all([
          apiFetch(API+"/v1/ai/models",{headers:headers(),cache:"no-store"}),
          apiFetch(API+"/v1/ai/settings",{headers:headers(),cache:"no-store"}),
          apiFetch(API+"/v1/ai/health",{headers:headers(),cache:"no-store"}),
        ]);
        if (!modelsResponse.ok || !settingsResponse.ok) {
          throw new Error("Local AI settings are unavailable.");
        }
        const [modelsData, settingsData, healthData] = await Promise.all([
          modelsResponse.json(), settingsResponse.json(),
          healthResponse.ok ? healthResponse.json() : Promise.resolve({status:"unavailable"}),
        ]);
        if (!active) return;
        const names = (modelsData.items||[]).map((item:{name:string})=>item.name).filter(Boolean);
        setAiModels(names);
        setAiModel(settingsData.model||"");
        setAiCanManage(Boolean(settingsData.can_manage));
        setAiStatus(healthData.status==="ready"
          ? (healthData.model_available ? "Local Ollama ready" : "Selected model is not installed")
          : "Local Ollama unavailable");
      } catch {
        if (active) setAiStatus("Local AI settings unavailable");
      }
    };
    void loadAiConfig();
    return () => { active = false; };
  },[headers,token]);

  const saveAiModel = async (model:string) => {
    if (!model || !aiCanManage) return;
    setSavingAiModel(true);
    try {
      const r=await apiFetch(API+"/v1/ai/settings",{
        method:"PUT",headers:headers(),body:JSON.stringify({model})
      });
      const data=await r.json();
      if(!r.ok) throw new Error(data.detail||"Could not save the local AI model.");
      setAiModel(data.model);
      setAiStatus("Local model saved for this workspace");
      setNotice("Workspace AI model updated.");
    } catch(e) {
      setNotice(e instanceof Error?e.message:"Could not save the local AI model.");
    } finally { setSavingAiModel(false); }
  };

  const load = useCallback(async (keepId?:string) => {
    setLoading(true); setNotice("");
    try {
      const query = filter === "all" ? "" : "&status="+encodeURIComponent(filter);
      const r = await apiFetch(API+"/v1/inbox/conversations?bucket="+new Date().toISOString().slice(0,7)+query+"&limit=100",{headers:headers(),cache:"no-store"});
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || (r.status===401 ? "Sign in to open your inbox." : "Could not load conversations."));
      const next:Conversation[] = data.items || [];
      setItems(next);
      const target = next.find(x=>x.conversation_id===(keepId || selected?.conversation_id)) || next[0] || null;
      setSelected(target);
    } catch(e) { setNotice(e instanceof Error ? e.message : "Could not load inbox."); }
    finally { setLoading(false); }
  },[filter,headers,selected?.conversation_id]);

  const loadMessages = useCallback(async (id:string) => {
    try {
      const r=await apiFetch(API+"/v1/inbox/conversations/"+id+"/messages?limit=200",{headers:headers(),cache:"no-store"});
      const data=await r.json();
      if(!r.ok) throw new Error(data.detail || "Could not load messages.");
      setMessages((data.items || []).slice().reverse());
    } catch(e) { setNotice(e instanceof Error ? e.message : "Could not load messages."); setMessages([]); }
  },[headers]);

  useEffect(()=>{ void load(); },[filter]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(()=>{ if(token()) apiFetch(API+"/v1/contacts?limit=200",{headers:headers(),cache:"no-store"}).then(r=>r.ok?r.json():{items:[]}).then(d=>setContacts(d.items||[])).catch(()=>setContacts([])); },[headers,token]);
  useEffect(()=>{ if(selected?.conversation_id) { void loadMessages(selected.conversation_id); setAssignee(selected.assignee_id || ""); } else setMessages([]); },[selected?.conversation_id,loadMessages]);

  const counts=useMemo(()=>({all:items.length,open:items.filter(x=>x.status==="open").length,pending:items.filter(x=>x.status==="pending").length,resolved:items.filter(x=>x.status==="resolved").length}),[items]);

  const update = async (patch:Record<string,unknown>) => {
    if(!selected) return;
    try {
      const r=await apiFetch(API+"/v1/inbox/conversations/"+selected.conversation_id,{method:"PATCH",headers:headers(),body:JSON.stringify(patch)});
      const data=await r.json(); if(!r.ok) throw new Error(data.detail || "Update failed.");
      await load(selected.conversation_id);
    } catch(e) { setNotice(e instanceof Error ? e.message : "Update failed."); }
  };
  const suggestReply = async () => {
    if(!selected) return;
    setSuggesting(true); setSuggestion(""); setNotice("");
    try {
      const r=await apiFetch(API+"/v1/ai/reply-suggestion",{method:"POST",headers:headers(),body:JSON.stringify({conversation_id:selected.conversation_id,tone:"friendly and professional",redact_personal_data:redactPersonalData,use_knowledge:useKnowledge})});
      const data=await r.json(); if(!r.ok) throw new Error(data.detail || "AI suggestion failed.");
      setSuggestion(data.suggestion || "");
      setSuggestionId(data.suggestion_id || "");
      setSuggestionEventDay(data.event_day || "");
      setSuggestionCreatedAt(data.created_at || "");
      setSuggestionFeedback("");
      setSuggestionRedacted(Boolean(data.redacted));
      setKnowledgeUsed(Array.isArray(data.knowledge_used)?data.knowledge_used:[]);
    } catch(e) { setNotice(e instanceof Error ? e.message : "AI suggestion failed."); }
    finally { setSuggesting(false); }
  };

  const syncEmail = async () => {
    setSyncingEmail(true); setNotice("");
    try {
      const r = await apiFetch(API+"/v1/inbox/email/sync", { method:"POST", headers:headers(), cache:"no-store" });
      const data = await r.json();
      if(!r.ok) throw new Error(data.detail || "Email synchronization failed.");
      setNotice("Email sync complete · " + data.processed_messages + " new messages imported" + (data.errors ? " · " + data.errors + " mailbox errors" : "") + ".");
      await load(selected?.conversation_id);
    } catch(e) {
      setNotice(e instanceof Error ? e.message : "Email synchronization failed.");
    } finally { setSyncingEmail(false); }
  };

  const submitSuggestionFeedback = async (rating:"helpful"|"not_helpful") => {
    if(!suggestionId || !suggestionEventDay || !suggestionCreatedAt) return;
    try {
      const r=await apiFetch(API+"/v1/ai/reply-suggestion/feedback",{
        method:"POST",headers:headers(),
        body:JSON.stringify({event_id:suggestionId,event_day:suggestionEventDay,created_at:suggestionCreatedAt,rating})
      });
      const data=await r.json(); if(!r.ok) throw new Error(data.detail||"Could not save AI feedback.");
      setSuggestionFeedback(rating==="helpful"?"Thanks for the feedback.":"Feedback recorded.");
    } catch(e) { setNotice(e instanceof Error?e.message:"Could not save AI feedback."); }
  };

  const sendNote = async () => {
    if(!selected || !draft.trim()) return;
    setSending(true); setNotice("");
    try {
      const r=await apiFetch(API+"/v1/inbox/conversations/"+selected.conversation_id+"/messages",{method:"POST",headers:headers(),body:JSON.stringify({direction:"internal",content:draft.trim(),message_type:"text",metadata:{visibility:"team"}})});
      const data=await r.json(); if(!r.ok) throw new Error(data.detail || "Could not add note.");
      setDraft(""); await loadMessages(selected.conversation_id); await load(selected.conversation_id);
    } catch(e) { setNotice(e instanceof Error ? e.message : "Could not add note."); }
    finally { setSending(false); }
  };

  return <main className="vy-inbox">
    <header className="vy-inbox-head"><div><div className="vy-eyebrow"><Inbox size={14}/> CUSTOMER COMMUNICATION</div><h1>Team Inbox</h1><p>Manage WhatsApp, Telegram and other customer conversations in one workspace.</p></div><div style={{display:"flex",gap:8,flexWrap:"wrap"}}><button className="vy-refresh" onClick={()=>void syncEmail()} disabled={syncingEmail}>{syncingEmail?<Loader2 className="spin" size={15}/>:<Mail size={15}/>} {syncingEmail?"Syncing email…":"Sync email"}</button><button className="vy-refresh" onClick={()=>void load(selected?.conversation_id)}><RefreshCw size={15}/> Refresh</button></div></header>
    {notice && <div className="vy-alert"><AlertCircle size={16}/>{notice}<button onClick={()=>setNotice("")}>Dismiss</button></div>}
    <section className="vy-inbox-layout">
      <aside className="vy-list-panel">
        <div className="vy-list-title"><b>Conversations</b><span>{items.length}</span></div>
        <div className="vy-filters">{(["all","open","pending","resolved"] as const).map(k=><button key={k} className={filter===k?"selected":""} onClick={()=>setFilter(k)}>{k[0].toUpperCase()+k.slice(1)} <small>{counts[k]}</small></button>)}</div>
        <div className="vy-conversation-list">
          {loading ? <div className="vy-empty"><Loader2 className="spin" size={20}/>Loading conversations…</div> : items.length===0 ? <div className="vy-empty"><MessageSquare size={22}/>No conversations in this view.</div> : items.map(c=><button key={c.conversation_id} className={"vy-conversation "+(selected?.conversation_id===c.conversation_id?"active":"")} onClick={()=>setSelected(c)}>
            <div className={"vy-channel "+c.channel}>{c.channel==="whatsapp"?"W":c.channel==="telegram"?"T":c.channel==="email"?"@":c.channel==="sms"?"S":"W"}</div>
            <div className="vy-conv-copy"><div className="vy-conv-top"><b>{c.subject || c.external_contact_id || (c.contact_id ? "Contact "+c.contact_id.slice(0,8) : "New "+(channelName[c.channel]||c.channel)+" contact")}</b><time>{stamp(c.updated_at)}</time></div><p>{c.last_message_preview || "No messages yet"}</p><div className="vy-conv-meta"><span>{channelName[c.channel]||c.channel}</span><i className={"status "+c.status}>{c.status}</i><i className={"priority "+c.priority}>{c.priority}</i></div></div><ChevronRight size={14}/>
          </button>)}
        </div>
      </aside>
      <section className="vy-thread-panel">
        {selected ? <>
          <div className="vy-thread-head"><div className="vy-customer-avatar"><UserRound size={19}/></div><div className="vy-thread-customer"><b>{selected.subject || selected.external_contact_id || "Customer conversation"}</b><small>{channelName[selected.channel]||selected.channel} · {selected.contact_id ? <a href={"/app/contacts/"+selected.contact_id} className="vy-customer-link">Open Customer 360 ↗</a> : "Contact not linked"}</small></div><label className="vy-status-select">Status<select value={selected.status} onChange={e=>void update({status:e.target.value})}><option value="open">Open</option><option value="pending">Pending</option><option value="resolved">Resolved</option><option value="closed">Closed</option></select></label></div>
          <div className="vy-thread-toolbar"><span><ShieldCheck size={14}/> Team workspace</span><label className="vy-contact-picker">Contact<select value={selected.contact_id||""} onChange={e=>void update({contact_id:e.target.value||null})}><option value="">Not linked</option>{contacts.map(contact=><option key={contact.contact_id} value={contact.contact_id}>{contact.full_name||contact.email||contact.contact_id}</option>)}</select></label><label className="vy-ai-redact-toggle" title="Search only this workspace’s tenant-owned knowledge library and include relevant snippets in the local prompt"><input type="checkbox" checked={useKnowledge} onChange={e=>setUseKnowledge(e.target.checked)}/> Use workspace knowledge</label><label className="vy-ai-redact-toggle" title="Masks email addresses and phone-like strings in conversation text and subject before sending it to local Ollama"><input type="checkbox" checked={redactPersonalData} onChange={e=>setRedactPersonalData(e.target.checked)}/> Mask emails/phones</label><label className="vy-ai-model-picker" title={aiStatus}>Local model<select value={aiModel} onChange={e=>void saveAiModel(e.target.value)} disabled={!aiCanManage||savingAiModel||aiModels.length===0}><option value="">{aiModels.length===0?"No local models found":"Select model"}</option>{aiModels.map(name=><option key={name} value={name}>{name}</option>)}</select><small>{aiStatus}</small></label><button className="vy-ai-suggest" onClick={()=>void suggestReply()} disabled={suggesting||!aiModel||!aiModels.includes(aiModel)}>{suggesting?<Loader2 className="spin" size={14}/>:<MessageSquare size={14}/>} {suggesting?"Generating…":"Suggest AI reply"}</button><label>Priority<select value={selected.priority} onChange={e=>void update({priority:e.target.value})}><option value="low">Low</option><option value="normal">Normal</option><option value="high">High</option><option value="urgent">Urgent</option></select></label><label className="vy-assignee">Assignee ID<input value={assignee} onChange={e=>setAssignee(e.target.value)} placeholder="Workspace member UUID"/><button onClick={()=>void update({assignee_id:assignee || null})}>Assign</button></label></div>
          <div className="vy-messages">
            {messages.length===0 ? <div className="vy-empty"><MessageSquare size={22}/>No messages in this conversation.</div> : messages.map(m=><article key={m.message_id} className={"vy-message "+m.direction}><div className="vy-message-kind">{m.direction==="internal"?"Internal team note":m.direction==="inbound"?(selected.channel==="email"?"Email received":"Customer"):(selected.channel==="email"?"Sent email":"Outbound record")}</div><p>{m.content}</p><time>{stamp(m.created_at)}{m.direction==="outbound" && m.delivery_status==="not_dispatched" ? " · Not sent (provider not connected)" : ""}</time></article>)}
          </div>
          {suggestion && <div className="vy-ai-suggestion"><div><b>Local AI reply suggestion</b><span>Generated with Ollama · Not sent · {suggestionRedacted?"Email/phone masking enabled":"Masking disabled"}</span></div><p>{suggestion}</p>{knowledgeUsed.length>0&&<small className="vy-ai-knowledge-sources">Knowledge used: {knowledgeUsed.map(item=>item.title).join(", ")}</small>}<div className="vy-ai-feedback"><button onClick={()=>void navigator.clipboard.writeText(suggestion)}>Copy suggestion</button><span><button disabled={!suggestionId||!!suggestionFeedback} onClick={()=>void submitSuggestionFeedback("helpful")}>Helpful</button><button disabled={!suggestionId||!!suggestionFeedback} onClick={()=>void submitSuggestionFeedback("not_helpful")}>Not helpful</button>{suggestionFeedback&&<small>{suggestionFeedback}</small>}</span></div></div>}
          <div className="vy-composer"><div className="vy-internal-label"><Users size={14}/> Internal note · visible to your team only</div><textarea value={draft} onChange={e=>setDraft(e.target.value)} placeholder="Write an internal note for your team…" rows={3}/><div className="vy-composer-foot"><span>Customer delivery is disabled until a channel provider is configured.</span><button disabled={sending || !draft.trim()} onClick={()=>void sendNote()}>{sending?<Loader2 className="spin" size={15}/>:<Send size={15}/>} Add note</button></div></div>
        </> : <div className="vy-empty vy-no-selection"><Inbox size={30}/><b>Select a conversation</b><span>Choose a customer conversation to view its history and collaborate.</span></div>}
      </section>
    </section>
    <footer className="vy-inbox-foot"><span><Tag size={13}/> VYTRON Team Inbox</span><span>Tenant-scoped · Cassandra-backed</span></footer>
  </main>;
}

"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import type { CSSProperties } from "react";
import { apiFetch } from "../../lib/api";
import { CheckCircle2, CircleAlert, Plus, RefreshCw, ShieldCheck } from "lucide-react";

const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type Template={template_id:string;name:string;channel:string;category?:string;subject?:string;body:string;status:string;created_at?:string;updated_at?:string};

export default function TemplatesPage(){
 const [items,setItems]=useState<Template[]>([]);
 const [name,setName]=useState("");
 const [channel,setChannel]=useState("email");
 const [category,setCategory]=useState("campaign");
 const [subject,setSubject]=useState("");
 const [body,setBody]=useState("");
 const [busy,setBusy]=useState(false);
 const [notice,setNotice]=useState("");
 const [error,setError]=useState("");
 const [token,setToken]=useState("");

 const call=useCallback(async(path:string,options:RequestInit={})=>{
  const headers=new Headers(options.headers||{});
  headers.set("Content-Type","application/json");
  if(token)headers.set("Authorization","Bearer "+token);
  const response=await apiFetch(API+path,{...options,headers,cache:"no-store"});
  const data=await response.json().catch(()=>({}));
  if(!response.ok)throw new Error(data.detail||"Request failed ("+response.status+")");
  return data;
 },[token]);

 const load=useCallback(async()=>{
  const data=await call("/v1/templates?limit=200");
  setItems(data.items||[]);
 },[call]);

 useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);
 useEffect(()=>{if(token)load().catch(e=>setError(e instanceof Error?e.message:"Could not load templates."));},[token,load]);

 async function create(event:FormEvent){
  event.preventDefault();setBusy(true);setError("");setNotice("");
  try{
   const result=await call("/v1/templates",{method:"POST",body:JSON.stringify({data:{name:name.trim(),channel,category:category.trim()||"campaign",...(channel==="email"?{subject:subject.trim()}:{}),body:body.trim(),status:"draft"}})});
   setName("");setSubject("");setBody("");
   setNotice("Draft template created. Review its wording and approval requirements before marking it approved.");
   await load();
  }catch(e){setError(e instanceof Error?e.message:"Could not create template.");}
  finally{setBusy(false);}
 }

 async function setStatus(template:Template,status:"approved"|"draft"){
  setBusy(true);setError("");setNotice("");
  try{
   await call("/v1/templates/"+template.template_id,{method:"PATCH",body:JSON.stringify({data:{status}})});
   setNotice(status==="approved"?"Template marked approved for VYTRON campaign eligibility.":"Template returned to draft.");
   await load();
  }catch(e){setError(e instanceof Error?e.message:"Could not update template.");}
  finally{setBusy(false);}
 }

 return <main style={{maxWidth:1080,margin:"0 auto",padding:"32px 24px 60px",color:"#172033"}}>
  <header style={{marginBottom:24}}>
   <p style={{fontSize:12,fontWeight:750,letterSpacing:".12em",color:"#64748b"}}>CAMPAIGN STUDIO</p>
   <h1 style={{fontSize:30,fontWeight:750,margin:"8px 0"}}>Message templates</h1>
   <p style={{color:"#64748b",maxWidth:760}}>Create reusable, tenant-owned templates and control whether they are eligible for campaign dispatch.</p>
  </header>
  {!token&&<div style={noticeStyle}>Sign in to view and manage workspace templates.</div>}
  {error&&<div role="alert" style={{...noticeStyle,color:"#b42318",borderColor:"#fecdca"}}><CircleAlert size={16}/>{error}</div>}
  {notice&&<div role="status" style={{...noticeStyle,color:"#067647",borderColor:"#abefc6"}}><CheckCircle2 size={16}/>{notice}</div>}

  <section style={cardStyle}>
   <h2 style={{fontSize:18,fontWeight:700,margin:"0 0 14px"}}>Create template draft</h2>
   <form onSubmit={create} style={{display:"grid",gap:13}}>
    <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(190px,1fr))",gap:12}}>
     <label style={fieldStyle}>Template name<input required minLength={2} maxLength={120} value={name} onChange={e=>setName(e.target.value)} style={inputStyle} placeholder="Welcome email"/></label>
     <label style={fieldStyle}>Channel<select value={channel} onChange={e=>setChannel(e.target.value)} style={inputStyle}><option value="email">Email</option><option value="whatsapp">WhatsApp</option><option value="telegram">Telegram</option><option value="sms">SMS</option></select></label>
     <label style={fieldStyle}>Category<input maxLength={80} value={category} onChange={e=>setCategory(e.target.value)} style={inputStyle} placeholder="campaign"/></label>
    </div>
    {channel==="email"&&<label style={fieldStyle}>Email subject<input required minLength={1} maxLength={998} value={subject} onChange={e=>setSubject(e.target.value)} style={inputStyle} placeholder="Reviewed subject line"/></label>}
    <label style={fieldStyle}>Template body<textarea required minLength={1} maxLength={20000} rows={7} value={body} onChange={e=>setBody(e.target.value)} style={{...inputStyle,resize:"vertical"}} placeholder="Write the approved customer-facing message. Use stable placeholders supported by your sending workflow."/></label>
    <div style={{display:"flex",justifyContent:"flex-end"}}><button type="submit" disabled={busy||!token} style={primaryButton}><Plus size={15}/> Save draft</button></div>
   </form>
  </section>

  <section style={{marginTop:22}}>
   <div style={{display:"flex",justifyContent:"space-between",alignItems:"center",marginBottom:12}}>
    <div><h2 style={{fontSize:18,fontWeight:700,margin:0}}>Workspace templates</h2><p style={{fontSize:13,color:"#667085",margin:"4px 0 0"}}>{items.length} loaded · up to 200</p></div>
    <button type="button" disabled={busy||!token} onClick={()=>void load()} style={secondaryButton}><RefreshCw size={15}/> Refresh</button>
   </div>
   <div style={{display:"grid",gap:12}}>
    {items.map(template=><article key={template.template_id} style={cardStyle}>
     <div style={{display:"flex",justifyContent:"space-between",gap:12,alignItems:"flex-start",flexWrap:"wrap"}}>
      <div style={{minWidth:0,flex:1}}>
       <div style={{display:"flex",gap:8,alignItems:"center",flexWrap:"wrap"}}>
        <h3 style={{fontSize:16,fontWeight:700,margin:0}}>{template.name}</h3>
        <span style={template.status==="approved"?approvedStyle:draftStyle}>{template.status||"draft"}</span>
        <span style={channelStyle}>{template.channel}</span>
       </div>
       <p style={{fontSize:12,color:"#667085",margin:"7px 0"}}>{template.category||"Uncategorized"} · ID {template.template_id}</p>
       {template.subject&&<p style={{fontSize:13,color:"#344054",margin:"4px 0"}}><b>Subject:</b> {template.subject}</p>}
       <pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere",fontFamily:"inherit",fontSize:13,lineHeight:1.5,color:"#475467",background:"#f8fafc",borderRadius:8,padding:12,margin:0,maxHeight:180,overflow:"auto"}}>{template.body}</pre>
      </div>
      <div style={{display:"flex",gap:8,flexWrap:"wrap"}}>
       {template.status==="approved"?<button disabled={busy} onClick={()=>void setStatus(template,"draft")} style={secondaryButton}>Return to draft</button>:<button disabled={busy||(template.channel==="email"&&(!template.subject?.trim()||!template.body?.trim()))} onClick={()=>void setStatus(template,"approved")} style={primaryButton}><ShieldCheck size={15}/> Mark approved</button>}
      </div>
     </div>
    </article>)}
    {!items.length&&<div style={{...cardStyle,color:"#667085",fontSize:14}}>No templates yet. Create a draft above.</div>}
   </div>
  </section>

  <section style={{...cardStyle,marginTop:20,background:"#f8fafc"}}>
   <h2 style={{fontSize:15,fontWeight:700,margin:"0 0 7px"}}>Approval requirements</h2>
   <p style={{fontSize:13,color:"#475467",lineHeight:1.6,margin:0}}>
    “Approved” is VYTRON’s internal campaign-eligibility flag. It does not represent approval by Meta, WhatsApp, Telegram, a regulator, or a messaging provider. For Resend Email, verify sender-domain ownership and your organisation’s consent and content requirements. WhatsApp and other unsupported channels remain blocked even when a template is marked approved.
   </p>
  </section>
 </main>;
}

const cardStyle:CSSProperties={background:"#fff",border:"1px solid #e4e7ec",borderRadius:14,padding:18,boxShadow:"0 1px 2px rgba(16,24,40,.04)"};
const fieldStyle:CSSProperties={display:"grid",gap:6,color:"#344054",fontSize:13,fontWeight:600};
const inputStyle:CSSProperties={width:"100%",border:"1px solid #d0d5dd",borderRadius:8,padding:"10px 11px",fontSize:14,fontFamily:"inherit",background:"#fff",color:"#172033"};
const primaryButton:CSSProperties={display:"inline-flex",alignItems:"center",gap:7,border:0,borderRadius:8,background:"#155eef",color:"#fff",padding:"9px 13px",fontSize:13,fontWeight:650,cursor:"pointer"};
const secondaryButton:CSSProperties={display:"inline-flex",alignItems:"center",gap:7,border:"1px solid #d0d5dd",borderRadius:8,background:"#fff",color:"#344054",padding:"9px 13px",fontSize:13,fontWeight:600,cursor:"pointer"};
const noticeStyle:CSSProperties={display:"flex",alignItems:"center",gap:8,border:"1px solid #e4e7ec",borderRadius:9,padding:"10px 12px",marginBottom:14,fontSize:13,color:"#344054"};
const approvedStyle:CSSProperties={borderRadius:999,padding:"4px 8px",background:"#ecfdf3",color:"#067647",fontSize:11,fontWeight:700};
const draftStyle:CSSProperties={borderRadius:999,padding:"4px 8px",background:"#f2f4f7",color:"#475467",fontSize:11,fontWeight:700};
const channelStyle:CSSProperties={borderRadius:999,padding:"4px 8px",background:"#eff8ff",color:"#175cd3",fontSize:11,fontWeight:650};

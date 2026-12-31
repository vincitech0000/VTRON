"use client";
import { useCallback, useEffect, useState } from "react";
import { apiFetch } from "../../../lib/api";

const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
type KnowledgeDoc = {
  document_id:string;
  title:string;
  tags:string[];
  status:string;
  created_at:string|null;
  updated_at:string|null;
};

export default function KnowledgePage(){
  const [token,setToken]=useState("");
  const [items,setItems]=useState<KnowledgeDoc[]>([]);
  const [title,setTitle]=useState("");
  const [body,setBody]=useState("");
  const [tags,setTags]=useState("");
  const [editing,setEditing]=useState<string|null>(null);
  const [query,setQuery]=useState("");
  const [results,setResults]=useState<{document_id:string;title:string;excerpt:string;score:number}[]>([]);
  const [busy,setBusy]=useState(false);
  const [loading,setLoading]=useState(true);
  const [notice,setNotice]=useState("");
  const [error,setError]=useState("");

  const call=useCallback(async(path:string,options:RequestInit={})=>{
    const response=await apiFetch(API+path,{
      ...options,
      headers:{"Content-Type":"application/json",Authorization:"Bearer "+token,...options.headers},
    });
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(typeof data.detail==="string"?data.detail:"Request failed ("+response.status+")");
    return data;
  },[token]);

  const load=useCallback(async()=>{
    if(!token)return;
    setLoading(true);
    try{const data=await call("/v1/ai/knowledge");setItems(data.items||[]);setError("");}
    catch(e){setError(e instanceof Error?e.message:"Unable to load the knowledge library.");}
    finally{setLoading(false);}
  },[call,token]);

  useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);
  useEffect(()=>{if(token)void load();else setLoading(false);},[token,load]);

  const reset=()=>{setTitle("");setBody("");setTags("");setEditing(null);};
  async function save(e:React.FormEvent){
    e.preventDefault();setBusy(true);setNotice("");setError("");
    try{
      const payload={title,body,tags:tags.split(",").map(x=>x.trim()).filter(Boolean)};
      if(editing)await call("/v1/ai/knowledge/"+editing,{method:"PUT",body:JSON.stringify(payload)});
      else await call("/v1/ai/knowledge",{method:"POST",body:JSON.stringify(payload)});
      reset();setNotice(editing?"Knowledge document updated.":"Knowledge document added.");await load();
    }catch(e){setError(e instanceof Error?e.message:"Could not save knowledge document.");}
    finally{setBusy(false);}
  }
  async function edit(doc:KnowledgeDoc){
    setBusy(true);setError("");
    try{
      const full=await call("/v1/ai/knowledge/"+doc.document_id);
      setEditing(doc.document_id);setTitle(full.title||doc.title);setBody(full.body||"");
      setTags((full.tags||doc.tags).join(", "));
      setNotice("Editing "+doc.title+". Save to replace the workspace document.");
      window.scrollTo({top:0,behavior:"smooth"});
    }catch(e){setError(e instanceof Error?e.message:"Could not load knowledge document.");}
    finally{setBusy(false);}
  }
  async function remove(doc:KnowledgeDoc){
    if(!window.confirm("Delete “"+doc.title+"” from the workspace knowledge library?"))return;
    setBusy(true);
    try{await call("/v1/ai/knowledge/"+doc.document_id,{method:"DELETE"});setNotice("Knowledge document deleted.");if(editing===doc.document_id)reset();await load();}
    catch(e){setError(e instanceof Error?e.message:"Could not delete document.");}
    finally{setBusy(false);}
  }
  async function search(e:React.FormEvent){
    e.preventDefault();setBusy(true);setError("");
    try{const data=await call("/v1/ai/knowledge/search",{method:"POST",body:JSON.stringify({query,limit:8})});setResults(data.items||[]);}
    catch(e){setError(e instanceof Error?e.message:"Knowledge search failed.");}
    finally{setBusy(false);}
  }
  return <main className="customer-page">
    <header className="customer-header"><div><p className="customer-eyebrow">LOCAL AI</p><h1>Workspace knowledge</h1><p>Manage tenant-owned reference notes for optional, local Ollama reply assistance.</p></div><span>{items.length}/300 documents</span></header>
    {notice&&<p role="status" className="customer-panel">{notice}</p>}
    {error&&<p role="alert" className="customer-error">{error}</p>}
    {!token&&<p className="customer-error">Sign in to access the workspace knowledge library.</p>}
    {token&&<section className="customer-panel">
      <h2>{editing?"Replace knowledge document":"Add knowledge document"}</h2>
      <p>Only workspace owners and admins can add, edit or delete documents. Keep internal reference text factual and avoid storing customer secrets.</p>
      <form className="campaign-form" onSubmit={save}>
        <label>Title<input minLength={2} maxLength={160} required value={title} onChange={e=>setTitle(e.target.value)} placeholder="e.g. Returns and refunds policy"/></label>
        <label>Tags (comma separated)<input maxLength={300} value={tags} onChange={e=>setTags(e.target.value)} placeholder="returns, policy, billing"/></label>
        <label>Full document text<textarea minLength={20} maxLength={12000} required rows={8} value={body} onChange={e=>setBody(e.target.value)} placeholder="Write the complete reference text. Editing replaces the previous document body."/></label>
        <div className="campaign-actions"><button type="submit" disabled={busy}>{busy?"Saving…":editing?"Save replacement":"Add to knowledge"}</button>{editing&&<button type="button" disabled={busy} onClick={reset}>Cancel</button>}</div>
      </form>
    </section>}
    {token&&<section className="customer-panel" style={{marginTop:18}}>
      <h2>Search knowledge</h2>
      <form className="campaign-form" onSubmit={search}>
        <label>Question or keywords<input value={query} onChange={e=>setQuery(e.target.value)} minLength={2} maxLength={300} required placeholder="e.g. how long are refunds processed?"/></label>
        <button disabled={busy||!query.trim()}>Find relevant notes</button>
      </form>
      {results.map(item=><article className="customer-record" key={item.document_id}><strong>{item.title}</strong><span>{item.excerpt}</span></article>)}
      {query&&results.length===0&&<p>No matching documents found. Search only checks active knowledge notes in this workspace.</p>}
    </section>}
    {token&&<section className="customer-panel" style={{marginTop:18}}>
      <h2>Knowledge documents <span>{items.length}</span></h2>
      {loading?<p>Loading workspace documents…</p>:items.length===0?<p>No knowledge documents added yet.</p>:items.map(doc=><article className="customer-record" key={doc.document_id}>
        <strong>{doc.title}</strong><span>{doc.tags.length?doc.tags.join(" · "):"No tags"} · {doc.status}</span>
        <small>Updated {doc.updated_at?new Date(doc.updated_at).toLocaleString():"—"}</small>
        <div className="campaign-actions"><button type="button" disabled={busy} onClick={()=>void edit(doc)}>Edit</button><button type="button" disabled={busy} onClick={()=>void remove(doc)}>Delete</button></div>
      </article>)}
    </section>}
    <p className="analytics-note">Knowledge is not used automatically. In Team Inbox, an agent must explicitly enable “Use workspace knowledge” before relevant excerpts are included in a local Ollama prompt. Search is tenant-scoped and limited to 300 documents.</p>
  </main>;
}

"use client";
import { apiFetch } from "../../../lib/api";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type Item={run_id:string;workflow_id:string;failed_at?:string;trigger_source?:string;attempts:number;error:string;payload:unknown;status:string;retry_count:number};
export default function WorkflowDeadLettersPage(){
 const [items,setItems]=useState<Item[]>([]);const [busy,setBusy]=useState(false);const [notice,setNotice]=useState("");const [loading,setLoading]=useState(true);
 const token=typeof window!=="undefined"?localStorage.getItem("vytron_token")||"":"";
 const headers=useCallback(()=>({"Content-Type":"application/json",Authorization:"Bearer "+token}),[token]);
 const load=useCallback(async()=>{setLoading(true);try{const r=await apiFetch(API+"/v1/workflow-dead-letters?limit=300",{headers:headers(),cache:"no-store"});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Could not load dead letters.");setItems(d.items||[]);}catch(e){setNotice(e instanceof Error?e.message:"Could not load dead letters.");}finally{setLoading(false);}},[headers]);
 useEffect(()=>{void load();},[load]);
 async function retry(item:Item){setBusy(true);setNotice("");try{const r=await apiFetch(API+"/v1/workflows/"+item.workflow_id+"/runs/"+item.run_id+"/retry",{method:"POST",headers:headers()});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Retry failed.");setNotice("Run queued again. Check execution history for its result.");await load();}catch(e){setNotice(e instanceof Error?e.message:"Retry failed.");}finally{setBusy(false);}}
 return <main className="customer-page"><header className="customer-header"><div><p className="customer-eyebrow">WORKFLOW OPERATIONS</p><h1>Dead-letter queue</h1><p>Inspect permanently failed runs and safely requeue them after fixing the cause.</p></div><Link href="/app/automations">Back to workflows</Link></header>
 {notice&&<p role="status" className="customer-panel">{notice}</p>}<section className="customer-panel"><h2>Failed workflow runs <span>{items.length}</span></h2>{loading?<p>Loading dead letters…</p>:items.length===0?<p>No dead-lettered workflow runs.</p>:<div className="customer-table">{items.map(item=><article className="customer-record" key={item.run_id} style={{padding:"16px 0",borderBottom:"1px solid #e5e7eb"}}><div style={{display:"flex",justifyContent:"space-between",gap:16,flexWrap:"wrap"}}><strong>{item.trigger_source||"Workflow run"} · {item.status}</strong><span>{item.failed_at?new Date(item.failed_at).toLocaleString():"—"}</span></div><p>Workflow: {item.workflow_id} · Run: {item.run_id}</p><p>Attempts: {item.attempts} · Operator retries: {item.retry_count}</p><p role="alert">{item.error}</p><button disabled={busy||item.status==="requeued"} onClick={()=>void retry(item)}>Requeue run</button></article>)}</div>}</section></main>;
}

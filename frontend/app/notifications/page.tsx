"use client";
import { apiFetch } from "../../lib/api";
import {useCallback,useEffect,useState} from "react";
const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type Notification={notification_id:string;created_at?:string;title:string;body:string;read_at?:string|null};
export default function NotificationsPage(){
 const [token,setToken]=useState("");const [items,setItems]=useState<Notification[]>([]);const [error,setError]=useState("");const [busy,setBusy]=useState("");
 const load=useCallback(async()=>{if(!token)return;const r=await apiFetch(API+"/v1/notifications?limit=100",{headers:{Authorization:"Bearer "+token},cache:"no-store"});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Unable to load notifications");setItems(d.items||[]);},[token]);
 useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);useEffect(()=>{if(token)load().catch(e=>setError(e.message));},[token,load]);
 async function markRead(id:string){setBusy(id);try{const r=await apiFetch(API+"/v1/notifications/"+id+"/read",{method:"POST",headers:{Authorization:"Bearer "+token}});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Could not mark as read");setItems(xs=>xs.map(x=>x.notification_id===id?{...x,read_at:d.read_at}:x));}catch(e){setError(e instanceof Error?e.message:"Could not mark as read");}finally{setBusy("");}}
 return <main className="notifications-page"><header><p>WORKSPACE</p><h1>Notifications</h1><span>Workflow and analytics alert notifications for your account.</span></header>{error&&<p className="notifications-error">{error}</p>}{!token?<p>Sign in to view notifications.</p>:items.length===0?<section className="notifications-empty">No notifications yet. Workflow notifications will appear here.</section>:<section className="notifications-list">{items.map(n=><article className={n.read_at?"notification-row read":"notification-row"} key={n.notification_id}><div><strong>{n.title}</strong><p>{n.body}</p><small>{n.created_at?new Date(n.created_at).toLocaleString():""}</small></div>{!n.read_at&&<button disabled={busy===n.notification_id} onClick={()=>void markRead(n.notification_id)}>{busy===n.notification_id?"Saving…":"Mark read"}</button>}</article>)}</section>}</main>;
}

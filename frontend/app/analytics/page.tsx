"use client";
import {useCallback,useEffect,useState} from "react";
const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type MetricKey="contacts_created"|"deals_created"|"tasks_created"|"conversations_created"|"inbound_messages"|"outbound_messages"|"campaigns_created"|"campaigns_scheduled";
type Data={days:number;totals:Record<MetricKey,number>;labels:Record<MetricKey,string>;series:(Record<MetricKey,number>&{date:string})[];note:string};
const keys:MetricKey[]=["contacts_created","deals_created","tasks_created","conversations_created","inbound_messages","outbound_messages","campaigns_created","campaigns_scheduled"];
export default function AnalyticsPage(){
 const [token,setToken]=useState("");const [days,setDays]=useState(7);const [data,setData]=useState<Data|null>(null);const [error,setError]=useState("");const [loading,setLoading]=useState(false);
 const load=useCallback(async()=>{if(!token)return;setLoading(true);setError("");try{const r=await fetch(API+"/v1/analytics/overview?days="+days,{headers:{Authorization:"Bearer "+token},cache:"no-store"});const d=await r.json();if(!r.ok)throw new Error(d.detail||"Analytics could not be loaded.");setData(d);}catch(e){setError(e instanceof Error?e.message:"Analytics could not be loaded.");}finally{setLoading(false);}},[token,days]);
 useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);useEffect(()=>{if(token)void load();},[token,load]);
 const max=Math.max(1,...(data?.series||[]).flatMap(x=>keys.map(k=>x[k]||0)));
 return <main className="analytics-page"><header className="analytics-head"><div><p className="analytics-eyebrow">WORKSPACE INTELLIGENCE</p><h1>Analytics</h1><p>Activity recorded by VYTRON across your workspace.</p></div><select value={days} onChange={e=>setDays(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></select></header>
 {error&&<p className="analytics-error">{error}</p>}{!token&&<p>Sign in to view workspace analytics.</p>}
 {loading&&!data?<p>Loading analytics…</p>:data&&<><section className="analytics-cards">{keys.map(k=><article key={k}><span>{data.labels[k]}</span><b>{data.totals[k].toLocaleString()}</b></article>)}</section><section className="analytics-panel"><h2>Daily activity</h2><p>Events by day. Bar height is scaled to the largest daily metric in this period.</p><div className="analytics-chart">{data.series.map(day=><div className="analytics-day" key={day.date}><div className="analytics-bars">{keys.map(k=><i key={k} title={data.labels[k]+": "+day[k]} style={{height:Math.max(2,(day[k]/max)*140)+"px"}}/>)}</div><small>{new Date(day.date+"T00:00:00Z").toLocaleDateString(undefined,{month:"short",day:"numeric",timeZone:"UTC"})}</small></div>)}</div><div className="analytics-legend">{keys.map(k=><span key={k}><i/> {data.labels[k]}</span>)}</div></section><p className="analytics-note">{data.note}</p></>}
 </main>;
}

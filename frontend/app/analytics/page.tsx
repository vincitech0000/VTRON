"use client";
import {useCallback,useEffect,useState} from "react";

const API=process.env.NEXT_PUBLIC_API_BASE_URL||"http://localhost:8000";
type MetricKey="contacts_created"|"deals_created"|"tasks_created"|"conversations_created"|"inbound_messages"|"outbound_messages"|"campaigns_created"|"campaigns_scheduled";
type Data={days:number;totals:Record<MetricKey,number>;labels:Record<MetricKey,string>;series:(Record<MetricKey,number>&{date:string})[];note:string};
type OutcomeKey="queued"|"sent"|"delivered"|"failed"|"suppressed";
type OutcomeCounts=Record<OutcomeKey,number>&{completed:number;delivered_rate:number};
type CampaignDeliveryData={
 days:number;timezone:string;totals:OutcomeCounts;
 series:({date:string}&Record<OutcomeKey,number>)[];
 channels:({channel:string}&OutcomeCounts)[];
 failure_reasons:{reason_code:string;count:number}[];
 campaigns:({campaign_id:string;name:string;channel:string}&OutcomeCounts)[];
 scanned_events:number;generated_at:string;note:string;
};
const keys:MetricKey[]=["contacts_created","deals_created","tasks_created","conversations_created","inbound_messages","outbound_messages","campaigns_created","campaigns_scheduled"];
const outcomeKeys:OutcomeKey[]=["queued","sent","delivered","failed","suppressed"];

export default function AnalyticsPage(){
 const [token,setToken]=useState("");
 const [days,setDays]=useState(7);
 const [data,setData]=useState<Data|null>(null);
 const [campaignData,setCampaignData]=useState<CampaignDeliveryData|null>(null);
 const [error,setError]=useState("");
 const [campaignError,setCampaignError]=useState("");
 const [loading,setLoading]=useState(false);
 const load=useCallback(async()=>{
  if(!token)return;
  setLoading(true);setError("");setCampaignError("");
  try{
   const r=await fetch(API+"/v1/analytics/overview?days="+days,{headers:{Authorization:"Bearer "+token},cache:"no-store"});
   const d=await r.json().catch(()=>({}));
   if(!r.ok)throw new Error(d.detail||"Workspace analytics could not be loaded.");
   setData(d);
   try{
    const cr=await fetch(API+"/v1/analytics/campaign-delivery?days="+days,{headers:{Authorization:"Bearer "+token},cache:"no-store"});
    const cd=await cr.json().catch(()=>({}));
    if(!cr.ok){
     const detail=cd.detail||"Campaign delivery analytics could not be loaded.";
     throw new Error(cr.status===413?detail+" Choose a shorter date range.":detail+" Confirm the campaign delivery analytics migration has been applied.");
    }
    setCampaignData(cd);
   }catch(e){
    setCampaignData(null);
    setCampaignError(e instanceof Error?e.message:"Campaign delivery analytics are unavailable.");
   }
  }catch(e){
   setError(e instanceof Error?e.message:"Analytics could not be loaded.");
  }finally{
   setLoading(false);
  }
 },[token,days]);
 useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);
 useEffect(()=>{if(token)void load();},[token,load]);

 const activityMax=Math.max(1,...(data?.series||[]).flatMap(x=>keys.map(k=>x[k]||0)));
 const deliveryMax=Math.max(1,...(campaignData?.series||[]).flatMap(x=>[x.delivered||0,x.failed||0,x.suppressed||0]));
 const fmt=(n:number)=>Number(n||0).toLocaleString();

 return <main className="analytics-page">
  <header className="analytics-head">
   <div><p className="analytics-eyebrow">WORKSPACE INTELLIGENCE</p><h1>Analytics</h1><p>Workspace activity and campaign delivery performance.</p></div>
   <div className="analytics-controls"><label htmlFor="analytics-days">Date range</label><select id="analytics-days" value={days} onChange={e=>setDays(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></select><button onClick={()=>void load()} disabled={loading||!token}>Refresh</button></div>
  </header>
  {error&&<p className="analytics-error">{error}</p>}
  {!token&&<p>Sign in to view workspace analytics.</p>}
  {loading&&!data?<p>Loading analytics…</p>:data&&<>
   <section className="analytics-section-head"><h2>Workspace activity</h2><span>Last {data.days} days · UTC</span></section>
   <section className="analytics-cards">{keys.map(k=><article key={k}><span>{data.labels[k]}</span><b>{fmt(data.totals[k])}</b></article>)}</section>
   <section className="analytics-panel"><h2>Daily workspace activity</h2><p>Event counts by day. Bar height is scaled to the largest daily metric in this period.</p><div className="analytics-chart">{data.series.map(day=><div className="analytics-day" key={day.date}><div className="analytics-bars">{keys.map(k=><i key={k} title={data.labels[k]+": "+day[k]} style={{height:Math.max(2,(day[k]/activityMax)*140)+"px"}}/>)}</div><small>{new Date(day.date+"T00:00:00Z").toLocaleDateString(undefined,{month:"short",day:"numeric",timeZone:"UTC"})}</small></div>)}</div><div className="analytics-legend">{keys.map(k=><span key={k}><i/> {data.labels[k]}</span>)}</div><p className="analytics-note">{data.note}</p></section>
  </>}

  <section className="analytics-section-head analytics-delivery-title"><div><h2>Campaign delivery analytics</h2><span>Delivery-state transitions recorded by VYTRON</span></div>{campaignData&&<small>{fmt(campaignData.scanned_events)} events scanned</small>}</section>
  {campaignError&&<p className="analytics-error">{campaignError}</p>}
  {campaignData&&<>
   <section className="analytics-cards analytics-delivery-cards">
    {outcomeKeys.map(k=><article key={k}><span>{k.charAt(0).toUpperCase()+k.slice(1)}</span><b>{fmt(campaignData.totals[k])}</b></article>)}
    <article><span>Delivered rate</span><b>{(campaignData.totals.delivered_rate*100).toFixed(1)}%</b></article>
   </section>
   <section className="analytics-panel">
    <h2>Daily delivery trends</h2><p>Delivered, failed and suppressed dispatch transitions by UTC day.</p>
    <div className="analytics-delivery-chart">{campaignData.series.map(day=><div className="analytics-delivery-day" key={day.date}>
     <div className="analytics-delivery-bars" title={"Delivered "+day.delivered+", failed "+day.failed+", suppressed "+day.suppressed}>
      <i className="analytics-delivered-bar" style={{height:Math.max(day.delivered?3:0,(day.delivered/deliveryMax)*140)+"px"}}/>
      <i className="analytics-failed-bar" style={{height:Math.max(day.failed?3:0,(day.failed/deliveryMax)*140)+"px"}}/>
      <i className="analytics-suppressed-bar" style={{height:Math.max(day.suppressed?3:0,(day.suppressed/deliveryMax)*140)+"px"}}/>
     </div><small>{new Date(day.date+"T00:00:00Z").toLocaleDateString(undefined,{month:"short",day:"numeric",timeZone:"UTC"})}</small>
    </div>)}</div>
    <div className="analytics-legend"><span><i className="analytics-delivered-dot"/>Delivered</span><span><i className="analytics-failed-dot"/>Failed</span><span><i className="analytics-suppressed-dot"/>Suppressed</span></div>
   </section>

   <div className="analytics-insight-grid">
    <section className="analytics-panel"><h2>Channel performance</h2><p>Outcome counts and delivered share of completed outcomes.</p><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Channel</th><th>Sent</th><th>Delivered</th><th>Failed</th><th>Suppressed</th><th>Rate</th></tr></thead><tbody>{campaignData.channels.map(channel=><tr key={channel.channel}><td>{channel.channel}</td><td>{fmt(channel.sent)}</td><td>{fmt(channel.delivered)}</td><td>{fmt(channel.failed)}</td><td>{fmt(channel.suppressed)}</td><td>{(channel.delivered_rate*100).toFixed(1)}%</td></tr>)}</tbody></table></div></section>
    <section className="analytics-panel"><h2>Failure reasons</h2><p>Normalized categories only; raw provider messages are not exposed here.</p>
     {campaignData.failure_reasons.length===0?<p className="analytics-empty">No failed dispatch transitions in this period.</p>:<div className="analytics-reason-list">{campaignData.failure_reasons.map(reason=><div key={reason.reason_code}><span>{reason.reason_code.replace(/_/g," ")}</span><b>{fmt(reason.count)}</b></div>)}</div>}
    </section>
   </div>

   <section className="analytics-panel"><h2>Campaign comparison</h2><p>Top campaigns ranked by completed delivery outcomes in the selected period.</p>
    {campaignData.campaigns.length===0?<p className="analytics-empty">No campaign delivery transitions have been recorded in this period.</p>:<div className="analytics-table-wrap"><table className="analytics-table analytics-campaign-table"><thead><tr><th>Campaign</th><th>Channel</th><th>Queued</th><th>Sent</th><th>Delivered</th><th>Failed</th><th>Suppressed</th><th>Delivered rate</th></tr></thead><tbody>{campaignData.campaigns.map(campaign=><tr key={campaign.campaign_id}><td><strong>{campaign.name}</strong><small>{campaign.campaign_id.slice(0,8)}</small></td><td>{campaign.channel}</td><td>{fmt(campaign.queued)}</td><td>{fmt(campaign.sent)}</td><td>{fmt(campaign.delivered)}</td><td>{fmt(campaign.failed)}</td><td>{fmt(campaign.suppressed)}</td><td>{(campaign.delivered_rate*100).toFixed(1)}%</td></tr>)}</tbody></table></div>}
   </section>
   <p className="analytics-note">{campaignData.note}</p>
  </>}
 </main>;
}

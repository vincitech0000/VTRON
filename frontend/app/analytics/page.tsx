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
type ReportSchedule={report_id:string;name:string;report_type:string;frequency:string;timezone:string;local_time:string;weekday:number;month_day:number;recipients:string[];enabled:boolean;next_run_at:string|null;last_run_at:string|null;last_status:string|null;max_attempts:number;retry_delay_seconds:number};
type ReportRun={run_id:string;report_id:string;report_name:string;report_type:string;trigger_type:string;scheduled_for:string|null;period_start:string|null;period_end:string|null;status:string;attempt_count:number;recipient_count:number;error_code:string|null;started_at:string|null;completed_at:string|null};
type ReportAudit={event_id:string;run_id:string;report_id:string;event_type:string;status:string;attempt_count:number;recipient_count:number;error_code:string|null;occurred_at:string|null};
type ReportDownload={download_id:string;report_type:string;file_format:string;period_start:string|null;period_end:string|null;file_name:string;file_size_bytes:number;actor_id:string|null;downloaded_at:string|null;expires_at:string|null};
type LifecycleData={
 months:number;timezone:string;range_start:string;range_end:string;
 funnel:{stage:string;event_type:string;contacts:number;conversion_from_previous:number|null;conversion_from_contacts:number}[];
 cohorts:{cohort_month:string;cohort_size:number;activity:{age_month:number;activity_month:string;active_contacts:number;retention_rate:number}[]}[];
 segments:{segment_id:string;name:string;contacts:number;conversations:number;deals:number;won_deals:number;conversation_rate:number;deal_rate:number;win_rate:number}[];
 scanned_events:number;generated_at:string;note:string;
};
const keys:MetricKey[]=["contacts_created","deals_created","tasks_created","conversations_created","inbound_messages","outbound_messages","campaigns_created","campaigns_scheduled"];
const outcomeKeys:OutcomeKey[]=["queued","sent","delivered","failed","suppressed"];

export default function AnalyticsPage(){
 const [token,setToken]=useState("");
 const [days,setDays]=useState(7);
 const [data,setData]=useState<Data|null>(null);
 const [campaignData,setCampaignData]=useState<CampaignDeliveryData|null>(null);
 const [lifecycleData,setLifecycleData]=useState<LifecycleData|null>(null);
 const [lifecycleMonths,setLifecycleMonths]=useState(12);
 const [startDate,setStartDate]=useState("");
 const [endDate,setEndDate]=useState("");
 const [dashboardWidgets,setDashboardWidgets]=useState<string[]>(["workspace_activity","campaign_delivery","customer_lifecycle"]);
 const [preferencesMessage,setPreferencesMessage]=useState("");
 const [schedules,setSchedules]=useState<ReportSchedule[]>([]);
 const [reportRuns,setReportRuns]=useState<ReportRun[]>([]);
 const [reportAudit,setReportAudit]=useState<ReportAudit[]>([]);
 const [reportDownloads,setReportDownloads]=useState<ReportDownload[]>([]);
 const [editingScheduleId,setEditingScheduleId]=useState<string|null>(null);
 const [editingRecipientIds,setEditingRecipientIds]=useState<string[]>([]);
 const [historyError,setHistoryError]=useState("");
 const [reportRetentionDays,setReportRetentionDays]=useState(30);
 const [scheduleMaxAttempts,setScheduleMaxAttempts]=useState(5);
 const [scheduleRetryDelay,setScheduleRetryDelay]=useState(30);
 const [scheduleName,setScheduleName]=useState("Weekly analytics");
 const [scheduleType,setScheduleType]=useState("overview");
 const [scheduleFrequency,setScheduleFrequency]=useState("weekly");
 const [scheduleTime,setScheduleTime]=useState("09:00");
 const [scheduleTimezone,setScheduleTimezone]=useState("Asia/Kolkata");
 const [scheduleRecipients,setScheduleRecipients]=useState("");
 const [scheduleWeekday,setScheduleWeekday]=useState(1);
 const [scheduleMonthDay,setScheduleMonthDay]=useState(1);
 const [scheduleMessage,setScheduleMessage]=useState("");
 const [error,setError]=useState("");
 const [campaignError,setCampaignError]=useState("");
 const [lifecycleError,setLifecycleError]=useState("");
 const [loading,setLoading]=useState(false);
 const load=useCallback(async()=>{
  if(!token)return;
  setLoading(true);setError("");setCampaignError("");setLifecycleError("");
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
   try{
    const lr=await fetch(API+"/v1/analytics/customer-lifecycle?months="+lifecycleMonths,{headers:{Authorization:"Bearer "+token},cache:"no-store"});
    const ld=await lr.json().catch(()=>({}));
    if(!lr.ok){
     const detail=ld.detail||"Customer lifecycle analytics could not be loaded.";
     throw new Error(lr.status===413?detail+" Choose a shorter month range.":detail+" Confirm the customer lifecycle analytics migration has been applied.");
    }
    setLifecycleData(ld);
   }catch(e){
    setLifecycleData(null);
    setLifecycleError(e instanceof Error?e.message:"Customer lifecycle analytics are unavailable.");
   }
  }catch(e){
   setError(e instanceof Error?e.message:"Analytics could not be loaded.");
  }finally{
   setLoading(false);
  }
 },[token,days,lifecycleMonths]);
 useEffect(()=>{setToken(localStorage.getItem("vytron_token")||"");},[]);
 useEffect(()=>{if(token)void load();},[token,load]);
 const loadReportHistory=useCallback(async()=>{if(!token)return;setHistoryError("");try{const headers={Authorization:"Bearer "+token};const [runsResponse,auditResponse,downloadsResponse,retentionResponse]=await Promise.all([fetch(API+"/v1/analytics/report-runs?months=3&limit=50",{headers,cache:"no-store"}),fetch(API+"/v1/analytics/report-delivery-audit?months=3&limit=100",{headers,cache:"no-store"}),fetch(API+"/v1/analytics/report-downloads?months=3&limit=100",{headers,cache:"no-store"}),fetch(API+"/v1/analytics/report-retention",{headers,cache:"no-store"})]);const [runs,audit,downloads,retention]=await Promise.all([runsResponse.json().catch(()=>({})),auditResponse.json().catch(()=>({})),downloadsResponse.json().catch(()=>({})),retentionResponse.json().catch(()=>({}))]);if(!runsResponse.ok||!auditResponse.ok||!downloadsResponse.ok||!retentionResponse.ok)throw new Error(runs.detail||audit.detail||downloads.detail||retention.detail||"Report history is available to workspace owners after the report history migration is applied.");setReportRuns(runs.items||[]);setReportAudit(audit.items||[]);setReportDownloads(downloads.items||[]);setReportRetentionDays(retention.retention_days||30);}catch(e){setHistoryError(e instanceof Error?e.message:"Report history could not be loaded.");}},[token]);
  useEffect(()=>{if(!token)return;fetch(API+"/v1/analytics/report-schedules",{headers:{Authorization:"Bearer "+token},cache:"no-store"}).then(r=>r.ok?r.json():null).then(d=>{if(d?.items)setSchedules(d.items);}).catch(()=>{});},[token]);
  useEffect(()=>{if(token)void loadReportHistory();},[token,loadReportHistory]);
 useEffect(()=>{if(!token)return;fetch(API+"/v1/analytics/dashboard-preferences",{headers:{Authorization:"Bearer "+token},cache:"no-store"}).then(r=>r.ok?r.json():null).then(d=>{if(d?.widgets)setDashboardWidgets(d.widgets);if(d?.default_days)setDays(d.default_days);}).catch(()=>{});},[token]);
 const exportCsv=async()=>{if(!token||!startDate||!endDate)return;setPreferencesMessage("");try{const r=await fetch(API+"/v1/analytics/export/overview.csv?start_date="+encodeURIComponent(startDate)+"&end_date="+encodeURIComponent(endDate),{headers:{Authorization:"Bearer "+token}});if(!r.ok){const d=await r.json().catch(()=>({}));throw new Error(d.detail||"CSV export failed.");}const blob=await r.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download="vytron-workspace-analytics.csv";document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);setPreferencesMessage("CSV generated and download request recorded.");void loadReportHistory();}catch(e){setPreferencesMessage(e instanceof Error?e.message:"CSV export failed.");}};
 const exportPdf=async(type:string)=>{if(!token||!startDate||!endDate)return;setPreferencesMessage("");try{const r=await fetch(API+"/v1/analytics/reports/generate",{method:"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({report_type:type,start_date:startDate,end_date:endDate})});if(!r.ok){const d=await r.json().catch(()=>({}));throw new Error(d.detail||"PDF report generation failed.");}const blob=await r.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download="vytron-"+type+".pdf";document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);setPreferencesMessage("PDF generated and download request recorded.");void loadReportHistory();}catch(e){setPreferencesMessage(e instanceof Error?e.message:"PDF report generation failed.");}};
 const createSchedule=async()=>{setScheduleMessage("");try{const payload={name:scheduleName,report_type:scheduleType,frequency:scheduleFrequency,timezone:scheduleTimezone,local_time:scheduleTime,weekday:scheduleWeekday,month_day:scheduleMonthDay,max_attempts:scheduleMaxAttempts,retry_delay_seconds:scheduleRetryDelay,...(scheduleRecipients.trim()?{recipient_emails:scheduleRecipients.split(",").map(x=>x.trim()).filter(Boolean)}:editingScheduleId?{recipients:editingRecipientIds}:{})};const url=API+"/v1/analytics/report-schedules"+(editingScheduleId?"/"+editingScheduleId:"");const r=await fetch(url,{method:editingScheduleId?"PUT":"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(payload)});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||(editingScheduleId?"Could not update report schedule.":"Could not create report schedule."));setScheduleMessage(editingScheduleId?"Schedule updated.":"Schedule created. Next delivery: "+(d.next_run_at?new Date(d.next_run_at).toLocaleString():"paused"));setEditingScheduleId(null);setEditingRecipientIds([]);setScheduleRecipients("");const list=await fetch(API+"/v1/analytics/report-schedules",{headers:{Authorization:"Bearer "+token},cache:"no-store"});const items=await list.json().catch(()=>({}));if(list.ok)setSchedules(items.items||[]);}catch(e){setScheduleMessage(e instanceof Error?e.message:"Could not save report schedule.");}};
 const editSchedule=(s:ReportSchedule)=>{setEditingScheduleId(s.report_id);setEditingRecipientIds(s.recipients||[]);setScheduleName(s.name);setScheduleType(s.report_type);setScheduleFrequency(s.frequency);setScheduleTime(s.local_time);setScheduleTimezone(s.timezone);setScheduleWeekday(s.weekday);setScheduleMonthDay(s.month_day);setScheduleMaxAttempts(s.max_attempts||5);setScheduleRetryDelay(s.retry_delay_seconds||30);setScheduleRecipients("");setScheduleMessage("Editing schedule. Leave recipients blank to keep the existing workspace members.");};
 const cancelScheduleEdit=()=>{setEditingScheduleId(null);setEditingRecipientIds([]);setScheduleRecipients("");setScheduleMessage("Schedule edit cancelled.");};
 const deleteSchedule=async(s:ReportSchedule)=>{if(!window.confirm("Delete the schedule \""+s.name+"\"? Past report history will be retained."))return;setScheduleMessage("");try{const r=await fetch(API+"/v1/analytics/report-schedules/"+s.report_id,{method:"DELETE",headers:{Authorization:"Bearer "+token}});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not delete report schedule.");setSchedules(current=>current.filter(x=>x.report_id!==s.report_id));if(editingScheduleId===s.report_id)cancelScheduleEdit();setScheduleMessage("Schedule deleted. Existing report history was retained.");}catch(e){setScheduleMessage(e instanceof Error?e.message:"Could not delete report schedule.");}};
 const toggleSchedule=async(s:ReportSchedule)=>{setScheduleMessage("");try{const r=await fetch(API+"/v1/analytics/report-schedules/"+s.report_id+"/enabled",{method:"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({enabled:!s.enabled})});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not update schedule.");setSchedules(current=>current.map(x=>x.report_id===s.report_id?{...x,...d}:x));}catch(e){setScheduleMessage(e instanceof Error?e.message:"Could not update schedule.");}};
 const moveWidget=(key:string,direction:-1|1)=>{setDashboardWidgets(current=>{const index=current.indexOf(key);const next=index+direction;if(index<0||next<0||next>=current.length)return current;const copy=[...current];[copy[index],copy[next]]=[copy[next],copy[index]];return copy;});};
 const saveDashboard=async()=>{setPreferencesMessage("");try{const r=await fetch(API+"/v1/analytics/dashboard-preferences",{method:"PUT",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({widgets:dashboardWidgets,default_days:days})});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not save dashboard preferences.");setPreferencesMessage("Dashboard layout saved.");}catch(e){setPreferencesMessage(e instanceof Error?e.message:"Could not save dashboard preferences.");}};

 const runScheduleNow=async(s:ReportSchedule)=>{setScheduleMessage("");try{const r=await fetch(API+"/v1/analytics/report-schedules/"+s.report_id+"/run-now",{method:"POST",headers:{Authorization:"Bearer "+token}});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not queue this report.");setScheduleMessage("Report queued for immediate delivery.");void loadReportHistory();}catch(e){setScheduleMessage(e instanceof Error?e.message:"Could not queue report.");}};
 const saveReportRetention=async()=>{setHistoryError("");try{const r=await fetch(API+"/v1/analytics/report-retention",{method:"PUT",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({retention_days:reportRetentionDays})});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not save report retention.");setReportRetentionDays(d.retention_days);setHistoryError("Report retention saved. It applies to newly generated files.");}catch(e){setHistoryError(e instanceof Error?e.message:"Could not save report retention.");}};
 const redownloadReport=async(item:ReportDownload)=>{try{const r=await fetch(API+"/v1/analytics/report-downloads/"+item.download_id+"/file",{headers:{Authorization:"Bearer "+token}});if(!r.ok){const d=await r.json().catch(()=>({}));throw new Error(d.detail||"Retained report is unavailable.");}const blob=await r.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download=item.file_name;document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);}catch(e){setHistoryError(e instanceof Error?e.message:"Could not download retained report.");}};
 const activityMax=Math.max(1,...(data?.series||[]).flatMap(x=>keys.map(k=>x[k]||0)));
 const deliveryMax=Math.max(1,...(campaignData?.series||[]).flatMap(x=>[x.delivered||0,x.failed||0,x.suppressed||0]));
 const fmt=(n:number)=>Number(n||0).toLocaleString();

 return <main className="analytics-page">
  <header className="analytics-head">
   <div><p className="analytics-eyebrow">WORKSPACE INTELLIGENCE</p><h1>Analytics</h1><p>Workspace activity and campaign delivery performance.</p></div>
   <div className="analytics-controls"><label htmlFor="analytics-days">Quick range</label><select id="analytics-days" value={days} onChange={e=>setDays(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></select><button onClick={()=>void load()} disabled={loading||!token}>Refresh</button></div>
  </header>
  <section className="analytics-panel analytics-export-panel"><h2>Custom report export</h2><p>Download workspace activity as CSV for a custom UTC date range (maximum 366 days).</p><div className="analytics-controls"><label>From <input type="date" value={startDate} onChange={e=>setStartDate(e.target.value)}/></label><label>To <input type="date" value={endDate} onChange={e=>setEndDate(e.target.value)}/></label><button onClick={()=>void exportCsv()} disabled={!token||!startDate||!endDate}>Export CSV</button><button onClick={()=>void exportPdf("overview")} disabled={!token||!startDate||!endDate}>Overview PDF</button><button onClick={()=>void exportPdf("campaign_delivery")} disabled={!token||!startDate||!endDate}>Campaign PDF</button><button onClick={()=>void exportPdf("customer_lifecycle")} disabled={!token||!startDate||!endDate}>Lifecycle PDF</button></div>{preferencesMessage&&<p className="analytics-note">{preferencesMessage}</p>}</section>
  <section className="analytics-panel analytics-export-panel"><h2>Dashboard layout</h2><p>Choose which analytics sections appear in this workspace. Saving layout is restricted to the workspace owner.</p><div className="analytics-controls">{[["workspace_activity","Workspace activity"],["campaign_delivery","Campaign delivery"],["customer_lifecycle","Customer lifecycle"]].map(([key,label])=><div className="analytics-widget-choice" key={key}><label><input type="checkbox" checked={dashboardWidgets.includes(key)} onChange={e=>setDashboardWidgets(current=>e.target.checked?[...current,key]:current.filter(item=>item!==key))}/> {label}</label><button type="button" onClick={()=>moveWidget(key,-1)} disabled={!dashboardWidgets.includes(key)||dashboardWidgets.indexOf(key)===0} aria-label={"Move "+label+" up"}>↑</button><button type="button" onClick={()=>moveWidget(key,1)} disabled={!dashboardWidgets.includes(key)||dashboardWidgets.indexOf(key)===dashboardWidgets.length-1} aria-label={"Move "+label+" down"}>↓</button></div>)}<label>Default date range<select value={days} onChange={e=>setDays(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></select></label><button onClick={()=>void saveDashboard()} disabled={!token||dashboardWidgets.length===0}>Save layout</button></div>{preferencesMessage&&<p className="analytics-note">{preferencesMessage}</p>}</section>
  <section className="analytics-panel analytics-export-panel"><h2>Scheduled reports</h2><p>Owner-managed email delivery. Recipients must be active members of this workspace. Times use the selected IANA timezone; weekly schedules use the selected weekday and monthly schedules use the selected day (1–28).</p><div className="analytics-controls"><label>Report name<input value={scheduleName} onChange={e=>setScheduleName(e.target.value)} maxLength={100}/></label><label>Report<select value={scheduleType} onChange={e=>setScheduleType(e.target.value)}><option value="overview">Workspace activity</option><option value="campaign_delivery">Campaign delivery</option><option value="customer_lifecycle">Customer lifecycle</option></select></label><label>Frequency<select value={scheduleFrequency} onChange={e=>setScheduleFrequency(e.target.value)}><option value="daily">Daily</option><option value="weekly">Weekly</option><option value="monthly">Monthly</option></select></label><label>Local time<input type="time" value={scheduleTime} onChange={e=>setScheduleTime(e.target.value)}/></label><label>Timezone<input value={scheduleTimezone} onChange={e=>setScheduleTimezone(e.target.value)} placeholder="Asia/Kolkata"/></label>{scheduleFrequency==="weekly"&&<label>Weekday<select value={scheduleWeekday} onChange={e=>setScheduleWeekday(Number(e.target.value))}><option value={0}>Monday</option><option value={1}>Tuesday</option><option value={2}>Wednesday</option><option value={3}>Thursday</option><option value={4}>Friday</option><option value={5}>Saturday</option><option value={6}>Sunday</option></select></label>}{scheduleFrequency==="monthly"&&<label>Day of month<input type="number" min={1} max={28} value={scheduleMonthDay} onChange={e=>setScheduleMonthDay(Number(e.target.value))}/></label>}<label className="analytics-recipient-field">Workspace member emails (comma-separated)<input value={scheduleRecipients} onChange={e=>setScheduleRecipients(e.target.value)} placeholder={editingScheduleId?"Leave blank to keep current recipients":"person@example.com, teammate@example.com"}/></label><label>Max delivery attempts<input type="number" min={1} max={10} value={scheduleMaxAttempts} onChange={e=>setScheduleMaxAttempts(Number(e.target.value))}/></label><label>Retry base delay (seconds)<input type="number" min={30} max={3600} value={scheduleRetryDelay} onChange={e=>setScheduleRetryDelay(Number(e.target.value))}/></label><button onClick={()=>void createSchedule()} disabled={!token||!scheduleName.trim()||(!scheduleRecipients.trim()&&(!editingScheduleId||editingRecipientIds.length===0))}>{editingScheduleId?"Save changes":"Create schedule"}</button>{editingScheduleId&&<button type="button" onClick={cancelScheduleEdit}>Cancel edit</button>}</div>{scheduleMessage&&<p className="analytics-note">{scheduleMessage}</p>}<div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Report</th><th>Schedule</th><th>Timezone</th><th>Next run</th><th>Status</th><th>Delivery policy</th><th>Action</th></tr></thead><tbody>{schedules.map(s=><tr key={s.report_id}><td>{s.name}<small>{s.report_type.replace(/_/g," ")}</small></td><td>{s.frequency} · {s.local_time}</td><td>{s.timezone}</td><td>{s.next_run_at?new Date(s.next_run_at).toLocaleString():"—"}</td><td>{s.enabled?"Enabled":"Paused"}{s.last_status&&<small>{s.last_status}</small>}</td><td>{s.max_attempts} attempts · {s.retry_delay_seconds}s base</td><td><div className="analytics-controls"><button onClick={()=>void runScheduleNow(s)}>Run now</button><button onClick={()=>editSchedule(s)}>Edit</button><button onClick={()=>void toggleSchedule(s)}>{s.enabled?"Pause":"Enable"}</button><button onClick={()=>void deleteSchedule(s)}>Delete</button></div></td></tr>)}</tbody></table>{schedules.length===0&&<p className="analytics-empty">No scheduled reports yet. Workspace owners can create one above.</p>}</div></section>
  <section className="analytics-panel analytics-export-panel"><div className="analytics-section-head"><div><h2>Report execution history</h2><span>Recent scheduled report attempts, periods and delivery outcomes.</span></div><button onClick={()=>void loadReportHistory()} disabled={!token}>Refresh history</button></div>{historyError&&<p className="analytics-error">{historyError}</p>}<div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Report</th><th>Period</th><th>Started</th><th>Status</th><th>Attempt</th><th>Recipients</th><th>Error category</th></tr></thead><tbody>{reportRuns.map(run=><tr key={run.run_id}><td>{run.report_name}<small>{run.report_type.replace(/_/g," ")}</small></td><td>{run.period_start||"—"} – {run.period_end||"—"}</td><td>{run.started_at?new Date(run.started_at).toLocaleString():"—"}</td><td>{run.status}</td><td>{run.attempt_count}</td><td>{run.recipient_count}</td><td>{run.error_code||"—"}</td></tr>)}</tbody></table>{reportRuns.length===0&&!historyError&&<p className="analytics-empty">No report attempts have been recorded yet.</p>}</div></section>
  <section className="analytics-panel analytics-export-panel"><h2>Report archive retention</h2><p>Generated files stay available for the configured number of days. Expiry cleanup runs in the analytics report worker.</p><div className="analytics-controls"><label>Keep generated reports for (1–365 days)<input type="number" min={1} max={365} value={reportRetentionDays} onChange={e=>setReportRetentionDays(Number(e.target.value))}/></label><button onClick={()=>void saveReportRetention()} disabled={!token||reportRetentionDays<1||reportRetentionDays>365}>Save retention</button></div></section>
  <section className="analytics-panel analytics-export-panel"><h2>Report download history</h2><p>Successfully generated CSV and PDF report files returned by VYTRON. This records the server-side download request, not confirmation that a browser saved the file.</p><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Generated</th><th>Report</th><th>Reporting period</th><th>File</th><th>Size</th><th>Expires</th><th>Requested by</th><th>Action</th></tr></thead><tbody>{reportDownloads.map(item=><tr key={item.download_id}><td>{item.downloaded_at?new Date(item.downloaded_at).toLocaleString():"—"}</td><td>{item.report_type.replace(/_/g," ")} ({item.file_format.toUpperCase()})</td><td>{item.period_start||"—"} – {item.period_end||"—"}</td><td>{item.file_name}</td><td>{(item.file_size_bytes/1024).toFixed(1)} KB</td><td>{item.expires_at?new Date(item.expires_at).toLocaleString():"—"}</td><td>{item.actor_id?item.actor_id.slice(0,8):"—"}</td><td><button onClick={()=>void redownloadReport(item)} disabled={!!item.expires_at&&new Date(item.expires_at).getTime()<=Date.now()}>Download again</button></td></tr>)}</tbody></table>{reportDownloads.length===0&&!historyError&&<p className="analytics-empty">No report downloads have been recorded yet.</p>}</div></section>
  <section className="analytics-panel analytics-export-panel"><h2>Delivery audit log</h2><p>Append-only delivery events. Recipient addresses and raw provider error messages are intentionally excluded.</p><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Time</th><th>Report ID</th><th>Event</th><th>Status</th><th>Attempt</th><th>Recipients</th><th>Error category</th></tr></thead><tbody>{reportAudit.map(event=><tr key={event.event_id}><td>{event.occurred_at?new Date(event.occurred_at).toLocaleString():"—"}</td><td><small>{event.report_id.slice(0,8)}</small></td><td>{event.event_type.replace(/_/g," ")}</td><td>{event.status}</td><td>{event.attempt_count}</td><td>{event.recipient_count}</td><td>{event.error_code||"—"}</td></tr>)}</tbody></table>{reportAudit.length===0&&!historyError&&<p className="analytics-empty">No delivery audit events have been recorded yet.</p>}</div></section>
  {error&&<p className="analytics-error">{error}</p>}
  {!token&&<p>Sign in to view workspace analytics.</p>}
  <div className="analytics-widget-stack"><section className="analytics-widget-order" style={{order:dashboardWidgets.indexOf("workspace_activity")}}>
  {dashboardWidgets.includes("workspace_activity")&&<>
  {loading&&!data?<p>Loading analytics…</p>:data&&<>
   <section className="analytics-section-head"><h2>Workspace activity</h2><span>Last {data.days} days · UTC</span></section>
   <section className="analytics-cards">{keys.map(k=><article key={k}><span>{data.labels[k]}</span><b>{fmt(data.totals[k])}</b></article>)}</section>
   <section className="analytics-panel"><h2>Daily workspace activity</h2><p>Event counts by day. Bar height is scaled to the largest daily metric in this period.</p><div className="analytics-chart">{data.series.map(day=><div className="analytics-day" key={day.date}><div className="analytics-bars">{keys.map(k=><i key={k} title={data.labels[k]+": "+day[k]} style={{height:Math.max(2,(day[k]/activityMax)*140)+"px"}}/>)}</div><small>{new Date(day.date+"T00:00:00Z").toLocaleDateString(undefined,{month:"short",day:"numeric",timeZone:"UTC"})}</small></div>)}</div><div className="analytics-legend">{keys.map(k=><span key={k}><i/> {data.labels[k]}</span>)}</div><p className="analytics-note">{data.note}</p></section>
  </>}

  </>}

  </section><section className="analytics-widget-order" style={{order:dashboardWidgets.indexOf("campaign_delivery")}}>
  {dashboardWidgets.includes("campaign_delivery")&&<>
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
  </>}
  </section><section className="analytics-widget-order" style={{order:dashboardWidgets.indexOf("customer_lifecycle")}}>
  {dashboardWidgets.includes("customer_lifecycle")&&<>
  <section className="analytics-section-head analytics-lifecycle-title">
   <div><h2>Customer lifecycle analytics</h2><span>Conversion funnels, monthly retention cohorts and segment performance</span></div>
   <label className="analytics-month-range">Cohort range<select value={lifecycleMonths} onChange={e=>setLifecycleMonths(Number(e.target.value))}><option value={3}>Last 3 months</option><option value={6}>Last 6 months</option><option value={12}>Last 12 months</option></select></label>
  </section>
  {lifecycleError&&<p className="analytics-error">{lifecycleError}</p>}
  {lifecycleData&&<>
   <div className="analytics-insight-grid">
    <section className="analytics-panel"><h2>Lifecycle conversion funnel</h2><p>Unique linked contacts reaching each recorded lifecycle stage.</p>
     <div className="analytics-funnel">{lifecycleData.funnel.map((stage,index)=>{
      const maxContacts=Math.max(1,lifecycleData.funnel[0]?.contacts||0);
      return <div className="analytics-funnel-row" key={stage.event_type}>
       <div><strong>{stage.stage}</strong><span>{fmt(stage.contacts)} contacts</span></div>
       <div className="analytics-funnel-track"><i style={{width:(stage.contacts/maxContacts*100)+"%"}}/></div>
       <small>{index===0?"Baseline":(stage.conversion_from_contacts*100).toFixed(1)+"% of contacts"}</small>
      </div>;
     })}</div>
     <p className="analytics-note">Stage counts use distinct contacts. A contact may advance through the funnel after their first recorded qualifying event.</p>
    </section>
    <section className="analytics-panel"><h2>Lifecycle coverage</h2><p>Data available for {lifecycleData.range_start} through {lifecycleData.range_end} (UTC).</p>
     <div className="analytics-lifecycle-stats"><div><b>{fmt(lifecycleData.funnel[0]?.contacts||0)}</b><span>Contacts observed</span></div><div><b>{fmt(lifecycleData.funnel[1]?.contacts||0)}</b><span>Conversation started</span></div><div><b>{fmt(lifecycleData.funnel[2]?.contacts||0)}</b><span>Deal created</span></div><div><b>{fmt(lifecycleData.funnel[3]?.contacts||0)}</b><span>Deal won</span></div></div>
     <p className="analytics-note">{fmt(lifecycleData.scanned_events)} lifecycle events scanned.</p>
    </section>
   </div>

   <section className="analytics-panel"><h2>Cohort retention</h2><p>Each row is a contact creation month. Cells show the share of that cohort with a recorded conversation, deal or inbound-message activity in each month.</p>
    {lifecycleData.cohorts.length===0?<p className="analytics-empty">No contact cohorts have been recorded in this range yet.</p>:<div className="analytics-table-wrap"><table className="analytics-table analytics-cohort-table"><thead><tr><th>Cohort</th><th>Contacts</th>{Array.from({length:lifecycleMonths},(_,i)=><th key={i}>M{i}</th>)}</tr></thead><tbody>{lifecycleData.cohorts.map(cohort=><tr key={cohort.cohort_month}><td>{new Date(cohort.cohort_month+"T00:00:00Z").toLocaleDateString(undefined,{month:"short",year:"numeric",timeZone:"UTC"})}</td><td>{fmt(cohort.cohort_size)}</td>{Array.from({length:lifecycleMonths},(_,age)=>{const cell=cohort.activity.find(x=>x.age_month===age);return <td key={age}>{cell?(cell.retention_rate*100).toFixed(1)+"%":"—"}</td>;})}</tr>)}</tbody></table></div>}
   </section>

   <section className="analytics-panel"><h2>Segment performance</h2><p>Contacts are attributed to user-defined segments using membership snapshots taken when each lifecycle event is recorded.</p>
    {lifecycleData.segments.length===0?<p className="analytics-empty">No segment-attributed lifecycle events are available yet. New qualifying contact activity will populate this report.</p>:<div className="analytics-table-wrap"><table className="analytics-table analytics-segment-table"><thead><tr><th>Segment</th><th>Contacts</th><th>Conversations</th><th>Deals</th><th>Won deals</th><th>Conversation rate</th><th>Deal rate</th><th>Win rate</th></tr></thead><tbody>{lifecycleData.segments.map(segment=><tr key={segment.segment_id}><td><strong>{segment.name}</strong><small>{segment.segment_id.slice(0,8)}</small></td><td>{fmt(segment.contacts)}</td><td>{fmt(segment.conversations)}</td><td>{fmt(segment.deals)}</td><td>{fmt(segment.won_deals)}</td><td>{(segment.conversation_rate*100).toFixed(1)}%</td><td>{(segment.deal_rate*100).toFixed(1)}%</td><td>{(segment.win_rate*100).toFixed(1)}%</td></tr>)}</tbody></table></div>}
   </section>
   <p className="analytics-note">{lifecycleData.note}</p>
  </>}
  </>}
  </section></div>
 </main>;
}

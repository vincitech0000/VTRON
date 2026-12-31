"use client";
import { apiFetch } from "../../lib/api";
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
type ReportSchedule={report_id:string;name:string;report_type:string;report_config?:{sections?:string[]};frequency:string;timezone:string;local_time:string;weekday:number;month_day:number;recipients:string[];enabled:boolean;next_run_at:string|null;last_run_at:string|null;last_status:string|null;max_attempts:number;retry_delay_seconds:number};
type ReportRun={run_id:string;report_id:string;report_name:string;report_type:string;trigger_type:string;scheduled_for:string|null;period_start:string|null;period_end:string|null;status:string;attempt_count:number;recipient_count:number;error_code:string|null;started_at:string|null;completed_at:string|null};
type ReportAudit={event_id:string;run_id:string;report_id:string;event_type:string;status:string;attempt_count:number;recipient_count:number;error_code:string|null;occurred_at:string|null};
type ReportDownload={download_id:string;report_type:string;file_format:string;period_start:string|null;period_end:string|null;file_name:string;file_size_bytes:number;actor_id:string|null;downloaded_at:string|null;expires_at:string|null};
type CustomChart={chart_id:string;name:string;metric:string;metric_label:string;chart_type:"bar"|"line"|"pie";days:number};
type CustomChartData=CustomChart&{series:{date:string;value:number}[];timezone:string};
type SharedReport={share_id:string;download_id:string;file_name:string;created_at:string|null;expires_at:string|null;revoked:boolean;expired:boolean};
type DeliveryMonitor={generated_at:string;schedules:{total:number;enabled:number;paused:number;retrying:number;failed:number};queue:{due_backlog:number;oldest_due_at:string|null;lag_seconds:number;scan_truncated:boolean;shards_checked:number};worker:{healthy:boolean;last_seen_at:string|null;age_seconds:number|null;last_success_at:string|null;last_error_code:string|null;processed_count:number;expired_files_count:number;poll_seconds:number};smtp_configured:boolean;recent_failed_runs_7d:number};
type AlertRecipient={user_id:string;email:string;display_name:string;role:string};
type AlertSlaMetric={targeted_alerts:number;met:number;breached:number;pending:number;not_configured:number;completed:number;compliance_percent:number|null;average_seconds:number|null;p50_seconds:number|null;p90_seconds:number|null};
type AlertAnalytics={generated_at:string;days:number;total_alerts:number;scan_truncated:boolean;status_counts:Record<string,number>;type_counts:Record<string,number>;acknowledgement_sla:AlertSlaMetric;resolution_sla:AlertSlaMetric;escalation:{scheduled:number;sent:number;cancelled_before_send:number;pending:number;overdue_pending:number;average_dispatch_delay_seconds:number|null;p50_dispatch_delay_seconds:number|null;p90_dispatch_delay_seconds:number|null;dispatch_on_time_percent:number|null};daily:{date:string;total:number;acknowledged:number;resolved:number;escalated:number}[];note:string};
type AlertAuditEntry={audit_id:string;event_id:string|null;rule_id:string|null;action:string;actor_id:string|null;status:string|null;occurred_at:string|null;details:Record<string,unknown>};
type AnalyticsAlertRule={rule_id:string;name:string;alert_type:"delivery_failure"|"queue_delay"|"metric_anomaly";config:Record<string,any>;enabled:boolean;cooldown_seconds:number;notification_user_ids:string[];escalation_after_seconds:number|null;escalation_user_ids:string[];ack_sla_seconds:number;resolution_sla_seconds:number;created_at:string|null;updated_at:string|null};
type AnalyticsAlertEvent={event_id:string;rule_id:string;rule_name:string;alert_type:string;severity:string;title:string;body:string;occurred_at:string|null;observed_value:string|null;threshold_value:string|null;delivery_channels:string;status:"open"|"acknowledged"|"resolved";acknowledged_by:string|null;acknowledged_at:string|null;resolved_by:string|null;resolved_at:string|null;escalation_at:string|null;escalated_at:string|null;escalation_channels:string|null};


type AgentWorkloadData={days:number;timezone:string;agents:{actor_id:string;outbound_messages:number;tasks_created:number;deals_created:number;total_actions:number}[];unattributed_events:Record<string,number>;scanned_events:number;note:string};
type RevenueData={as_of:string;source:string;currency_groups:{currency:string;won_deal_count:number;open_deal_count:number;lost_deal_count:number;won_deal_value:string;open_pipeline_value:string;lost_deal_value:string}[];deal_count:number;skipped_invalid_values:number;note:string};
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
 const [agentWorkload,setAgentWorkload]=useState<AgentWorkloadData|null>(null);
 const [agentWorkloadError,setAgentWorkloadError]=useState("");
 const [revenueData,setRevenueData]=useState<RevenueData|null>(null);
 const [revenueError,setRevenueError]=useState("");
 const [lifecycleMonths,setLifecycleMonths]=useState(12);
 const [startDate,setStartDate]=useState("");
 const [endDate,setEndDate]=useState("");
 const [dashboardWidgets,setDashboardWidgets]=useState<string[]>(["workspace_activity","campaign_delivery","customer_lifecycle"]);
 const [preferencesMessage,setPreferencesMessage]=useState("");
 const [schedules,setSchedules]=useState<ReportSchedule[]>([]);
 const [reportRuns,setReportRuns]=useState<ReportRun[]>([]);
 const [runStatusFilter,setRunStatusFilter]=useState("");
 const [runTriggerFilter,setRunTriggerFilter]=useState("");
 const [reportAudit,setReportAudit]=useState<ReportAudit[]>([]);
 const [reportDownloads,setReportDownloads]=useState<ReportDownload[]>([]);
 const [customCharts,setCustomCharts]=useState<CustomChart[]>([]);
 const [customChartData,setCustomChartData]=useState<Record<string,CustomChartData>>({});
 const [chartName,setChartName]=useState("New contacts");
 const [chartMetric,setChartMetric]=useState<MetricKey>("contacts_created");
 const [chartType,setChartType]=useState<"bar"|"line"|"pie">("bar");
 const [chartDays,setChartDays]=useState(30);
 const [editingChartId,setEditingChartId]=useState<string|null>(null);
 const [chartMessage,setChartMessage]=useState("");
 const [sharedReports,setSharedReports]=useState<SharedReport[]>([]);
 const [shareDownloadId,setShareDownloadId]=useState("");
 const [shareDays,setShareDays]=useState(7);
 const [sharedLink,setSharedLink]=useState("");
 const [sharingMessage,setSharingMessage]=useState("");
 const [deliveryMonitor,setDeliveryMonitor]=useState<DeliveryMonitor|null>(null);
 const [alertRules,setAlertRules]=useState<AnalyticsAlertRule[]>([]);
 const [alertEvents,setAlertEvents]=useState<AnalyticsAlertEvent[]>([]);
 const [alertAnalytics,setAlertAnalytics]=useState<AlertAnalytics|null>(null);
 const [alertAnalyticsDays,setAlertAnalyticsDays]=useState(30);
 const [alertAuditRows,setAlertAuditRows]=useState<AlertAuditEntry[]>([]);
 const [alertAuditEventId,setAlertAuditEventId]=useState<string|null>(null);
 const [alertEventAudit,setAlertEventAudit]=useState<AlertAuditEntry[]>([]);
 const [alertAuditError,setAlertAuditError]=useState("");
 const [alertRecipients,setAlertRecipients]=useState<AlertRecipient[]>([]);
 const [alertNotificationUserIds,setAlertNotificationUserIds]=useState<string[]>([]);
 const [alertEscalationUserIds,setAlertEscalationUserIds]=useState<string[]>([]);
 const [alertEscalationAfter,setAlertEscalationAfter]=useState(0);
 const [alertName,setAlertName]=useState("Report delivery failures");
 const [alertType,setAlertType]=useState<"delivery_failure"|"queue_delay"|"metric_anomaly">("delivery_failure");
 const [alertQueueThreshold,setAlertQueueThreshold]=useState(300);
 const [alertMetric,setAlertMetric]=useState<MetricKey>("contacts_created");
 const [alertBaselineDays,setAlertBaselineDays]=useState(7);
 const [alertThresholdPercent,setAlertThresholdPercent]=useState(50);
 const [alertDirection,setAlertDirection]=useState<"any"|"increase"|"decrease">("any");
 const [alertCooldown,setAlertCooldown]=useState(900);
 const [alertAckSla,setAlertAckSla]=useState(900);
 const [alertResolutionSla,setAlertResolutionSla]=useState(3600);
 const [editingAlertRuleId,setEditingAlertRuleId]=useState<string|null>(null);
 const [alertMessage,setAlertMessage]=useState("");
 const [alertError,setAlertError]=useState("");

 const [advancedError,setAdvancedError]=useState("");

 const [editingScheduleId,setEditingScheduleId]=useState<string|null>(null);
 const [editingRecipientIds,setEditingRecipientIds]=useState<string[]>([]);
 const [historyError,setHistoryError]=useState("");
 const [reportRetentionDays,setReportRetentionDays]=useState(30);
 const [scheduleMaxAttempts,setScheduleMaxAttempts]=useState(5);
 const [scheduleRetryDelay,setScheduleRetryDelay]=useState(30);
 const [scheduleName,setScheduleName]=useState("Weekly analytics");
 const [scheduleType,setScheduleType]=useState("overview");
 const [alertReportSections,setAlertReportSections]=useState<string[]>(["summary","acknowledgement_sla","resolution_sla","escalation_performance","daily_trend","recent_events","audit_log"]);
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
   const r=await apiFetch(API+"/v1/analytics/overview?days="+days,{headers:{Authorization:"Bearer "+token},cache:"no-store"});
   const d=await r.json().catch(()=>({}));
   if(!r.ok)throw new Error(d.detail||"Workspace analytics could not be loaded.");
   setData(d);
   try{
    const [workloadResponse,revenueResponse]=await Promise.all([
     apiFetch(API+"/v1/analytics/agent-workload?days="+days,{headers:{Authorization:"Bearer "+token},cache:"no-store"}),
     apiFetch(API+"/v1/analytics/revenue",{headers:{Authorization:"Bearer "+token},cache:"no-store"})
    ]);
    const [workload,revenue]=await Promise.all([
     workloadResponse.json().catch(()=>({})),revenueResponse.json().catch(()=>({}))
    ]);
    if(!workloadResponse.ok)throw new Error(workload.detail||"Agent workload metrics could not be loaded.");
    setAgentWorkload(workload);setAgentWorkloadError("");
    if(!revenueResponse.ok)throw new Error(revenue.detail||"Revenue snapshot could not be loaded.");
    setRevenueData(revenue);setRevenueError("");
   }catch(e){
    const message=e instanceof Error?e.message:"Advanced commercial metrics could not be loaded.";
    setAgentWorkload(null);setRevenueData(null);
    setAgentWorkloadError(message);setRevenueError(message);
   }
   try{
    const cr=await apiFetch(API+"/v1/analytics/campaign-delivery?days="+days,{headers:{Authorization:"Bearer "+token},cache:"no-store"});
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
    const lr=await apiFetch(API+"/v1/analytics/customer-lifecycle?months="+lifecycleMonths,{headers:{Authorization:"Bearer "+token},cache:"no-store"});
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
 const loadReportHistory=useCallback(async()=>{if(!token)return;setHistoryError("");try{const headers={Authorization:"Bearer "+token};const runQuery=new URLSearchParams({months:"3",limit:"50"});if(runStatusFilter)runQuery.set("status",runStatusFilter);if(runTriggerFilter)runQuery.set("trigger_type",runTriggerFilter);const [runsResponse,auditResponse,downloadsResponse,retentionResponse]=await Promise.all([apiFetch(API+"/v1/analytics/report-runs?"+runQuery.toString(),{headers,cache:"no-store"}),apiFetch(API+"/v1/analytics/report-delivery-audit?months=3&limit=100",{headers,cache:"no-store"}),apiFetch(API+"/v1/analytics/report-downloads?months=3&limit=100",{headers,cache:"no-store"}),apiFetch(API+"/v1/analytics/report-retention",{headers,cache:"no-store"})]);const [runs,audit,downloads,retention]=await Promise.all([runsResponse.json().catch(()=>({})),auditResponse.json().catch(()=>({})),downloadsResponse.json().catch(()=>({})),retentionResponse.json().catch(()=>({}))]);if(!runsResponse.ok||!auditResponse.ok||!downloadsResponse.ok||!retentionResponse.ok)throw new Error(runs.detail||audit.detail||downloads.detail||retention.detail||"Report history is available to workspace owners after the report history migration is applied.");setReportRuns(runs.items||[]);setReportAudit(audit.items||[]);setReportDownloads(downloads.items||[]);setReportRetentionDays(retention.retention_days||30);}catch(e){setHistoryError(e instanceof Error?e.message:"Report history could not be loaded.");}},[token,runStatusFilter,runTriggerFilter]);
  useEffect(()=>{if(!token)return;apiFetch(API+"/v1/analytics/report-schedules",{headers:{Authorization:"Bearer "+token},cache:"no-store"}).then(r=>r.ok?r.json():null).then(d=>{if(d?.items)setSchedules(d.items);}).catch(()=>{});},[token]);
  useEffect(()=>{if(token)void loadReportHistory();},[token,loadReportHistory]);

 useEffect(()=>{if(!token)return;apiFetch(API+"/v1/analytics/dashboard-preferences",{headers:{Authorization:"Bearer "+token},cache:"no-store"}).then(r=>r.ok?r.json():null).then(d=>{if(d?.widgets)setDashboardWidgets(d.widgets);if(d?.default_days)setDays(d.default_days);}).catch(()=>{});},[token]);
 const exportReportRuns=async()=>{if(!token)return;try{const query=new URLSearchParams({months:"3"});if(runStatusFilter)query.set("status",runStatusFilter);if(runTriggerFilter)query.set("trigger_type",runTriggerFilter);const response=await apiFetch(API+"/v1/analytics/export/report-runs.csv?"+query.toString(),{headers:{Authorization:"Bearer "+token},cache:"no-store"});if(!response.ok){const body=await response.json().catch(()=>({}));throw new Error(body.detail||"Report history export failed.");}const blob=await response.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download="vytron-report-execution-history.csv";document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);}catch(e){setHistoryError(e instanceof Error?e.message:"Report history export failed.");}};
 const exportCsv=async()=>{if(!token||!startDate||!endDate)return;setPreferencesMessage("");try{const r=await apiFetch(API+"/v1/analytics/export/overview.csv?start_date="+encodeURIComponent(startDate)+"&end_date="+encodeURIComponent(endDate),{headers:{Authorization:"Bearer "+token}});if(!r.ok){const d=await r.json().catch(()=>({}));throw new Error(d.detail||"CSV export failed.");}const blob=await r.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download="vytron-workspace-analytics.csv";document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);setPreferencesMessage("CSV generated and download request recorded.");void loadReportHistory();}catch(e){setPreferencesMessage(e instanceof Error?e.message:"CSV export failed.");}};
 const exportCsvFile=async(path:string,fileName:string,label:string)=>{
  if(!token||!startDate||!endDate)return;
  setPreferencesMessage("");
  try{
   const response=await apiFetch(API+path,{headers:{Authorization:"Bearer "+token},cache:"no-store"});
   if(!response.ok){const body=await response.json().catch(()=>({}));throw new Error(body.detail||label+" failed.");}
   const blob=await response.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");
   a.href=url;a.download=fileName;document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);
   setPreferencesMessage(label+" generated and download request recorded.");void loadReportHistory();
  }catch(e){setPreferencesMessage(e instanceof Error?e.message:label+" failed.");}
 };
 const exportAlertCsv=()=>exportCsvFile("/v1/analytics/export/alerts.csv?start_date="+encodeURIComponent(startDate)+"&end_date="+encodeURIComponent(endDate),"vytron-alert-sla.csv","Alert SLA CSV export");
 const exportAlertAuditCsv=()=>exportCsvFile("/v1/analytics/export/alert-audit.csv?start_date="+encodeURIComponent(startDate)+"&end_date="+encodeURIComponent(endDate),"vytron-alert-audit.csv","Alert audit CSV export");
 const exportAlertXlsx=()=>exportCsvFile("/v1/analytics/export/alert-management.xlsx?start_date="+encodeURIComponent(startDate)+"&end_date="+encodeURIComponent(endDate),"vytron-alert-management.xlsx","Executive XLSX report");
 const exportPdf=async(type:string)=>{if(!token||!startDate||!endDate)return;setPreferencesMessage("");try{const r=await apiFetch(API+"/v1/analytics/reports/generate",{method:"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({report_type:type,start_date:startDate,end_date:endDate,...(type==="alert_sla"?{report_config:{sections:alertReportSections}}:{})})});if(!r.ok){const d=await r.json().catch(()=>({}));throw new Error(d.detail||"PDF report generation failed.");}const blob=await r.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download="vytron-"+type+".pdf";document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);setPreferencesMessage("PDF generated and download request recorded.");void loadReportHistory();}catch(e){setPreferencesMessage(e instanceof Error?e.message:"PDF report generation failed.");}};
 const createSchedule=async()=>{setScheduleMessage("");try{const payload={name:scheduleName,report_type:scheduleType,report_config:scheduleType==="alert_sla"?{sections:alertReportSections}:{},frequency:scheduleFrequency,timezone:scheduleTimezone,local_time:scheduleTime,weekday:scheduleWeekday,month_day:scheduleMonthDay,max_attempts:scheduleMaxAttempts,retry_delay_seconds:scheduleRetryDelay,...(scheduleRecipients.trim()?{recipient_emails:scheduleRecipients.split(",").map(x=>x.trim()).filter(Boolean)}:editingScheduleId?{recipients:editingRecipientIds}:{})};const url=API+"/v1/analytics/report-schedules"+(editingScheduleId?"/"+editingScheduleId:"");const r=await apiFetch(url,{method:editingScheduleId?"PUT":"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(payload)});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||(editingScheduleId?"Could not update report schedule.":"Could not create report schedule."));setScheduleMessage(editingScheduleId?"Schedule updated.":"Schedule created. Next delivery: "+(d.next_run_at?new Date(d.next_run_at).toLocaleString():"paused"));setEditingScheduleId(null);setEditingRecipientIds([]);setScheduleRecipients("");const list=await apiFetch(API+"/v1/analytics/report-schedules",{headers:{Authorization:"Bearer "+token},cache:"no-store"});const items=await list.json().catch(()=>({}));if(list.ok)setSchedules(items.items||[]);}catch(e){setScheduleMessage(e instanceof Error?e.message:"Could not save report schedule.");}};
 const editSchedule=(s:ReportSchedule)=>{setEditingScheduleId(s.report_id);setEditingRecipientIds(s.recipients||[]);setScheduleName(s.name);setScheduleType(s.report_type);if(s.report_config?.sections?.length)setAlertReportSections(s.report_config.sections);setScheduleFrequency(s.frequency);setScheduleTime(s.local_time);setScheduleTimezone(s.timezone);setScheduleWeekday(s.weekday);setScheduleMonthDay(s.month_day);setScheduleMaxAttempts(s.max_attempts||5);setScheduleRetryDelay(s.retry_delay_seconds||30);setScheduleRecipients("");setScheduleMessage("Editing schedule. Leave recipients blank to keep the existing workspace members.");};
 const cancelScheduleEdit=()=>{setEditingScheduleId(null);setEditingRecipientIds([]);setScheduleRecipients("");setScheduleMessage("Schedule edit cancelled.");};
 const deleteSchedule=async(s:ReportSchedule)=>{if(!window.confirm("Delete the schedule \""+s.name+"\"? Past report history will be retained."))return;setScheduleMessage("");try{const r=await apiFetch(API+"/v1/analytics/report-schedules/"+s.report_id,{method:"DELETE",headers:{Authorization:"Bearer "+token}});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not delete report schedule.");setSchedules(current=>current.filter(x=>x.report_id!==s.report_id));if(editingScheduleId===s.report_id)cancelScheduleEdit();setScheduleMessage("Schedule deleted. Existing report history was retained.");}catch(e){setScheduleMessage(e instanceof Error?e.message:"Could not delete report schedule.");}};
 const toggleSchedule=async(s:ReportSchedule)=>{setScheduleMessage("");try{const r=await apiFetch(API+"/v1/analytics/report-schedules/"+s.report_id+"/enabled",{method:"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({enabled:!s.enabled})});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not update schedule.");setSchedules(current=>current.map(x=>x.report_id===s.report_id?{...x,...d}:x));}catch(e){setScheduleMessage(e instanceof Error?e.message:"Could not update schedule.");}};
 const moveWidget=(key:string,direction:-1|1)=>{setDashboardWidgets(current=>{const index=current.indexOf(key);const next=index+direction;if(index<0||next<0||next>=current.length)return current;const copy=[...current];[copy[index],copy[next]]=[copy[next],copy[index]];return copy;});};
 const saveDashboard=async()=>{setPreferencesMessage("");try{const r=await apiFetch(API+"/v1/analytics/dashboard-preferences",{method:"PUT",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({widgets:dashboardWidgets,default_days:days})});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not save dashboard preferences.");setPreferencesMessage("Dashboard layout saved.");}catch(e){setPreferencesMessage(e instanceof Error?e.message:"Could not save dashboard preferences.");}};
 const loadAdvancedAnalytics=useCallback(async()=>{
  if(!token)return;
  setAdvancedError("");
  try{
   const chartsResponse=await apiFetch(API+"/v1/analytics/custom-charts",{headers:{Authorization:"Bearer "+token},cache:"no-store"});
   const chartsBody=await chartsResponse.json().catch(()=>({}));
   if(!chartsResponse.ok)throw new Error(chartsBody.detail||"Custom charts could not be loaded. Apply the advanced analytics migration.");
   const items:CustomChart[]=chartsBody.items||[];
   setCustomCharts(items);
   const detailResults=await Promise.all(items.map(async chart=>{
    const response=await apiFetch(API+"/v1/analytics/custom-charts/"+chart.chart_id+"/data",{headers:{Authorization:"Bearer "+token},cache:"no-store"});
    const body=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(body.detail||"A saved chart could not be loaded.");
    return [chart.chart_id,body] as const;
   }));
   setCustomChartData(Object.fromEntries(detailResults));
  }catch(e){setAdvancedError(e instanceof Error?e.message:"Advanced analytics could not be loaded.");}
  try{
   const [sharesResponse,monitorResponse]=await Promise.all([
    apiFetch(API+"/v1/analytics/shared-reports?limit=100",{headers:{Authorization:"Bearer "+token},cache:"no-store"}),
    apiFetch(API+"/v1/analytics/report-delivery-monitor",{headers:{Authorization:"Bearer "+token},cache:"no-store"})
   ]);
   if(sharesResponse.ok){const body=await sharesResponse.json();setSharedReports(body.items||[]);}
   if(monitorResponse.ok)setDeliveryMonitor(await monitorResponse.json());
  }catch(e){setAdvancedError(e instanceof Error?e.message:"Delivery monitoring is unavailable.");}
 },[token]);
 const saveCustomChart=async()=>{
  setChartMessage("");
  try{
   const payload={name:chartName,metric:chartMetric,chart_type:chartType,days:chartDays};
   const url=API+"/v1/analytics/custom-charts"+(editingChartId?"/"+editingChartId:"");
   const response=await apiFetch(url,{method:editingChartId?"PUT":"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify(payload)});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not save custom chart.");
   setChartMessage(editingChartId?"Saved chart updated.":"Custom chart saved.");
   setEditingChartId(null);
   await loadAdvancedAnalytics();
  }catch(e){setChartMessage(e instanceof Error?e.message:"Could not save custom chart.");}
 };
 const editCustomChart=(chart:CustomChart)=>{
  setEditingChartId(chart.chart_id);setChartName(chart.name);setChartMetric(chart.metric as MetricKey);setChartType(chart.chart_type);setChartDays(chart.days);
 };
 const deleteCustomChart=async(chart:CustomChart)=>{
  if(!window.confirm("Delete the saved chart \""+chart.name+"\"?"))return;
  try{
   const response=await apiFetch(API+"/v1/analytics/custom-charts/"+chart.chart_id,{method:"DELETE",headers:{Authorization:"Bearer "+token}});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not delete saved chart.");
   setChartMessage("Saved chart deleted.");await loadAdvancedAnalytics();
  }catch(e){setChartMessage(e instanceof Error?e.message:"Could not delete saved chart.");}
 };
 const createReportShare=async()=>{
  setSharingMessage("");setSharedLink("");
  try{
   const response=await apiFetch(API+"/v1/analytics/shared-reports",{method:"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({download_id:shareDownloadId,expires_in_days:shareDays})});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not create a shared report link.");
   const link=API+body.share_path;setSharedLink(link);
   try{await navigator.clipboard.writeText(link);setSharingMessage("Share link created and copied. Anyone with the link can access this file until it expires or is revoked.");}
   catch{setSharingMessage("Share link created. Copy the link shown below; anyone with it can access this file until it expires or is revoked.");}
   await loadAdvancedAnalytics();
  }catch(e){setSharingMessage(e instanceof Error?e.message:"Could not create shared report link.");}
 };
 const revokeReportShare=async(item:SharedReport)=>{
  try{
   const response=await apiFetch(API+"/v1/analytics/shared-reports/"+item.share_id,{method:"DELETE",headers:{Authorization:"Bearer "+token}});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not revoke this link.");
   setSharingMessage("Share link revoked.");await loadAdvancedAnalytics();
  }catch(e){setSharingMessage(e instanceof Error?e.message:"Could not revoke share link.");}
 };
 useEffect(()=>{if(token)void loadAdvancedAnalytics();},[token,loadAdvancedAnalytics]);
 useEffect(()=>{if(!token)return;const timer=window.setInterval(()=>{void loadAdvancedAnalytics();void loadReportHistory();},60000);return()=>window.clearInterval(timer);},[token,loadAdvancedAnalytics,loadReportHistory]);

 const loadAlertData=useCallback(async()=>{
  if(!token)return;
  setAlertError("");
  try{
   const [rulesResponse,eventsResponse,recipientsResponse,analyticsResponse,auditResponse]=await Promise.all([
    apiFetch(API+"/v1/analytics/alert-rules",{headers:{Authorization:"Bearer "+token},cache:"no-store"}),
    apiFetch(API+"/v1/analytics/alerts?months=1&limit=100",{headers:{Authorization:"Bearer "+token},cache:"no-store"}),
    apiFetch(API+"/v1/analytics/alert-recipients",{headers:{Authorization:"Bearer "+token},cache:"no-store"}),
    apiFetch(API+"/v1/analytics/alert-analytics?days="+alertAnalyticsDays,{headers:{Authorization:"Bearer "+token},cache:"no-store"}),
    apiFetch(API+"/v1/analytics/alert-audit?months=1&limit=100",{headers:{Authorization:"Bearer "+token},cache:"no-store"})
   ]);
   const [rulesBody,eventsBody,recipientsBody,analyticsBody,auditBody]=await Promise.all([
    rulesResponse.json().catch(()=>({})),eventsResponse.json().catch(()=>({})),
    recipientsResponse.json().catch(()=>({})),analyticsResponse.json().catch(()=>({})),auditResponse.json().catch(()=>({}))
   ]);
   if(!rulesResponse.ok||!eventsResponse.ok||!recipientsResponse.ok||!analyticsResponse.ok||!auditResponse.ok)
    throw new Error(rulesBody.detail||eventsBody.detail||recipientsBody.detail||analyticsBody.detail||auditBody.detail||"Analytics alerts require the alert reporting migration.");
   setAlertRules(rulesBody.items||[]);
   setAlertEvents(eventsBody.items||[]);
   setAlertRecipients(recipientsBody.items||[]);
   setAlertAnalytics(analyticsBody);
   setAlertAuditRows(auditBody.items||[]);
  }catch(e){setAlertError(e instanceof Error?e.message:"Analytics alerts could not be loaded.");}
 },[token,alertAnalyticsDays]);
 const saveAlertRule=async()=>{
  setAlertMessage("");setAlertError("");
  const config=alertType==="delivery_failure"?{}:alertType==="queue_delay"?{threshold_seconds:alertQueueThreshold}:{metric:alertMetric,baseline_days:alertBaselineDays,threshold_percent:alertThresholdPercent,direction:alertDirection,minimum_baseline:5};
  try{
   const url=API+"/v1/analytics/alert-rules"+(editingAlertRuleId?"/"+editingAlertRuleId:"");
   const response=await apiFetch(url,{method:editingAlertRuleId?"PUT":"POST",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({name:alertName,alert_type:alertType,config,cooldown_seconds:alertCooldown,enabled:true,notification_user_ids:alertNotificationUserIds,escalation_after_seconds:alertEscalationAfter>0?alertEscalationAfter:null,escalation_user_ids:alertEscalationAfter>0?alertEscalationUserIds:[],ack_sla_seconds:alertAckSla,resolution_sla_seconds:alertResolutionSla})});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not save analytics alert rule.");
   setAlertMessage(editingAlertRuleId?"Alert rule updated.":"Alert rule created.");
   setEditingAlertRuleId(null);setAlertName("Report delivery failures");setAlertType("delivery_failure");setAlertCooldown(900);setAlertNotificationUserIds([]);setAlertEscalationUserIds([]);setAlertEscalationAfter(0);setAlertAckSla(900);setAlertResolutionSla(3600);
   await loadAlertData();
  }catch(e){setAlertMessage(e instanceof Error?e.message:"Could not save alert rule.");}
 };
 const editAlertRule=(rule:AnalyticsAlertRule)=>{
  setEditingAlertRuleId(rule.rule_id);setAlertName(rule.name);setAlertType(rule.alert_type);setAlertCooldown(rule.cooldown_seconds||900);setAlertNotificationUserIds(rule.notification_user_ids||[]);setAlertEscalationUserIds(rule.escalation_user_ids||[]);setAlertEscalationAfter(rule.escalation_after_seconds||0);setAlertAckSla(rule.ack_sla_seconds||900);setAlertResolutionSla(rule.resolution_sla_seconds||3600);
  if(rule.alert_type==="queue_delay")setAlertQueueThreshold(Number(rule.config.threshold_seconds||300));
  if(rule.alert_type==="metric_anomaly"){setAlertMetric(rule.config.metric as MetricKey);setAlertBaselineDays(Number(rule.config.baseline_days||7));setAlertThresholdPercent(Number(rule.config.threshold_percent||50));setAlertDirection(rule.config.direction||"any");}
 };
 const toggleAlertRule=async(rule:AnalyticsAlertRule)=>{
  try{
   const response=await apiFetch(API+"/v1/analytics/alert-rules/"+rule.rule_id,{method:"PUT",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({name:rule.name,alert_type:rule.alert_type,config:rule.config,cooldown_seconds:rule.cooldown_seconds,enabled:!rule.enabled,notification_user_ids:rule.notification_user_ids||[],escalation_after_seconds:rule.escalation_after_seconds||null,escalation_user_ids:rule.escalation_user_ids||[],ack_sla_seconds:rule.ack_sla_seconds||900,resolution_sla_seconds:rule.resolution_sla_seconds||3600})});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not update alert rule.");
   setAlertMessage(rule.enabled?"Alert rule paused.":"Alert rule enabled.");await loadAlertData();
  }catch(e){setAlertMessage(e instanceof Error?e.message:"Could not update alert rule.");}
 };
 const deleteAlertRule=async(rule:AnalyticsAlertRule)=>{
  if(!window.confirm("Delete the alert rule \""+rule.name+"\"?"))return;
  try{
   const response=await apiFetch(API+"/v1/analytics/alert-rules/"+rule.rule_id,{method:"DELETE",headers:{Authorization:"Bearer "+token}});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not delete alert rule.");
   setAlertMessage("Alert rule deleted.");await loadAlertData();
  }catch(e){setAlertMessage(e instanceof Error?e.message:"Could not delete alert rule.");}
 };
 const cancelAlertEdit=()=>{setEditingAlertRuleId(null);setAlertName("Report delivery failures");setAlertType("delivery_failure");setAlertCooldown(900);setAlertNotificationUserIds([]);setAlertEscalationUserIds([]);setAlertEscalationAfter(0);setAlertAckSla(900);setAlertResolutionSla(3600);setAlertMessage("Alert rule edit cancelled.");};
 const loadAlertEventAudit=async(event:AnalyticsAlertEvent)=>{
  setAlertAuditEventId(event.event_id);setAlertAuditError("");
  try{
   const response=await apiFetch(API+"/v1/analytics/alerts/"+event.event_id+"/audit",{headers:{Authorization:"Bearer "+token},cache:"no-store"});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not load event audit trail.");
   setAlertEventAudit(body.items||[]);
  }catch(e){setAlertAuditError(e instanceof Error?e.message:"Could not load event audit trail.");}
 };
 const changeAlertEvent=async(event:AnalyticsAlertEvent,action:"acknowledge"|"resolve")=>{
  setAlertError("");
  try{
   const response=await apiFetch(API+"/v1/analytics/alerts/"+event.event_id+"/"+action,{method:"POST",headers:{Authorization:"Bearer "+token}});
   const body=await response.json().catch(()=>({}));
   if(!response.ok)throw new Error(body.detail||"Could not update alert event.");
   setAlertMessage(action==="acknowledge"?"Alert acknowledged.":"Alert resolved.");
   await loadAlertData();
  }catch(e){setAlertError(e instanceof Error?e.message:"Could not update alert event.");}
 };
 useEffect(()=>{if(token)void loadAlertData();},[token,loadAlertData]);
 const chartGradient=(series:{date:string;value:number}[])=>{
  const colors=["#2563eb","#0d9488","#f59e0b","#8b5cf6","#e11d48","#64748b"];
  const total=series.reduce((sum,item)=>sum+item.value,0)||1;
  let cursor=0;
  const slices=series.map((item,index)=>{const start=cursor;cursor+=item.value/total*100;return colors[index%colors.length]+" "+start+"% "+cursor+"%";});
  return "conic-gradient("+slices.join(",")+")";
 };


 const retryReportRun=async(run:ReportRun)=>{if(!run.started_at)return;setHistoryError("");try{const month=new Date(run.started_at).toISOString().slice(0,7)+"-01";const r=await apiFetch(API+"/v1/analytics/report-runs/"+run.run_id+"/retry?run_month="+encodeURIComponent(month),{method:"POST",headers:{Authorization:"Bearer "+token}});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not queue failed report retry.");setHistoryError("Retry queued for the original reporting period.");await loadReportHistory();void loadAdvancedAnalytics();}catch(e){setHistoryError(e instanceof Error?e.message:"Could not queue failed report retry.");}};
  const runScheduleNow=async(s:ReportSchedule)=>{setScheduleMessage("");try{const r=await apiFetch(API+"/v1/analytics/report-schedules/"+s.report_id+"/run-now",{method:"POST",headers:{Authorization:"Bearer "+token}});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not queue this report.");setScheduleMessage("Report queued for immediate delivery.");void loadReportHistory();}catch(e){setScheduleMessage(e instanceof Error?e.message:"Could not queue report.");}};
 const saveReportRetention=async()=>{setHistoryError("");try{const r=await apiFetch(API+"/v1/analytics/report-retention",{method:"PUT",headers:{Authorization:"Bearer "+token,"Content-Type":"application/json"},body:JSON.stringify({retention_days:reportRetentionDays})});const d=await r.json().catch(()=>({}));if(!r.ok)throw new Error(d.detail||"Could not save report retention.");setReportRetentionDays(d.retention_days);setHistoryError("Report retention saved. It applies to newly generated files.");}catch(e){setHistoryError(e instanceof Error?e.message:"Could not save report retention.");}};
 const redownloadReport=async(item:ReportDownload)=>{try{const r=await apiFetch(API+"/v1/analytics/report-downloads/"+item.download_id+"/file",{headers:{Authorization:"Bearer "+token}});if(!r.ok){const d=await r.json().catch(()=>({}));throw new Error(d.detail||"Retained report is unavailable.");}const blob=await r.blob();const url=URL.createObjectURL(blob);const a=document.createElement("a");a.href=url;a.download=item.file_name;document.body.appendChild(a);a.click();a.remove();URL.revokeObjectURL(url);}catch(e){setHistoryError(e instanceof Error?e.message:"Could not download retained report.");}};
 const activityMax=Math.max(1,...(data?.series||[]).flatMap(x=>keys.map(k=>x[k]||0)));
 const deliveryMax=Math.max(1,...(campaignData?.series||[]).flatMap(x=>[x.delivered||0,x.failed||0,x.suppressed||0]));
 const fmt=(n:number)=>Number(n||0).toLocaleString();

 return <main className="analytics-page">
  <header className="analytics-head">
   <div><p className="analytics-eyebrow">WORKSPACE INTELLIGENCE</p><h1>Analytics</h1><p>Workspace activity and campaign delivery performance.</p></div>
   <div className="analytics-controls"><label htmlFor="analytics-days">Quick range</label><select id="analytics-days" value={days} onChange={e=>setDays(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></select><button onClick={()=>void load()} disabled={loading||!token}>Refresh</button></div>
  </header>
  <section className="analytics-panel analytics-export-panel"><h2>Custom report export</h2><p>Download workspace activity as CSV for a custom UTC date range (maximum 366 days).</p><div className="analytics-controls"><label>From <input type="date" value={startDate} onChange={e=>setStartDate(e.target.value)}/></label><label>To <input type="date" value={endDate} onChange={e=>setEndDate(e.target.value)}/></label><button onClick={()=>void exportCsv()} disabled={!token||!startDate||!endDate}>Export CSV</button><button onClick={()=>void exportPdf("overview")} disabled={!token||!startDate||!endDate}>Overview PDF</button><button onClick={()=>void exportPdf("campaign_delivery")} disabled={!token||!startDate||!endDate}>Campaign PDF</button><button onClick={()=>void exportPdf("customer_lifecycle")} disabled={!token||!startDate||!endDate}>Lifecycle PDF</button><button onClick={()=>void exportPdf("alert_sla")} disabled={!token||!startDate||!endDate}>Alert SLA PDF</button><button onClick={()=>void exportAlertCsv()} disabled={!token||!startDate||!endDate}>Alert SLA CSV</button><button onClick={()=>void exportAlertAuditCsv()} disabled={!token||!startDate||!endDate}>Alert audit CSV</button></div><div className="analytics-recipient-field"><strong>Alert management report sections</strong><small>Choose the sections used in alert SLA PDF exports and scheduled management reports.</small><div className="analytics-controls">{[["summary","Summary"],["acknowledgement_sla","Acknowledgement SLA"],["resolution_sla","Resolution SLA"],["escalation_performance","Escalation performance"],["daily_trend","Daily trend"],["recent_events","Recent alerts"],["audit_log","Audit trail"]].map(([value,label])=><label key={value}><input type="checkbox" checked={alertReportSections.includes(value)} onChange={e=>setAlertReportSections(current=>e.target.checked?[...current,value]:current.filter(item=>item!==value))}/>{label}</label>)}</div></div>{preferencesMessage&&<p className="analytics-note">{preferencesMessage}</p>}</section>
  <section className="analytics-panel analytics-export-panel"><h2>Dashboard layout</h2><p>Choose which analytics sections appear in this workspace. Saving layout is restricted to the workspace owner.</p><div className="analytics-controls">{[["workspace_activity","Workspace activity"],["campaign_delivery","Campaign delivery"],["customer_lifecycle","Customer lifecycle"]].map(([key,label])=><div className="analytics-widget-choice" key={key}><label><input type="checkbox" checked={dashboardWidgets.includes(key)} onChange={e=>setDashboardWidgets(current=>e.target.checked?[...current,key]:current.filter(item=>item!==key))}/> {label}</label><button type="button" onClick={()=>moveWidget(key,-1)} disabled={!dashboardWidgets.includes(key)||dashboardWidgets.indexOf(key)===0} aria-label={"Move "+label+" up"}>↑</button><button type="button" onClick={()=>moveWidget(key,1)} disabled={!dashboardWidgets.includes(key)||dashboardWidgets.indexOf(key)===dashboardWidgets.length-1} aria-label={"Move "+label+" down"}>↓</button></div>)}<label>Default date range<select value={days} onChange={e=>setDays(Number(e.target.value))}><option value={7}>Last 7 days</option><option value={14}>Last 14 days</option><option value={30}>Last 30 days</option></select></label><button onClick={()=>void saveDashboard()} disabled={!token||dashboardWidgets.length===0}>Save layout</button></div>{preferencesMessage&&<p className="analytics-note">{preferencesMessage}</p>}</section>
  <section className="analytics-panel analytics-export-panel"><h2>Custom chart builder</h2><p>Build charts from approved workspace activity metrics. Saved definitions and results are tenant-scoped.</p><div className="analytics-controls"><label>Chart name<input value={chartName} onChange={e=>setChartName(e.target.value)} maxLength={60}/></label><label>Metric<select value={chartMetric} onChange={e=>setChartMetric(e.target.value as MetricKey)}>{keys.map(key=><option key={key} value={key}>{key.replace(/_/g," ")}</option>)}</select></label><label>Chart type<select value={chartType} onChange={e=>setChartType(e.target.value as "bar"|"line"|"pie")}><option value="bar">Bar</option><option value="line">Line</option><option value="pie">Pie</option></select></label><label>Date range<select value={chartDays} onChange={e=>setChartDays(Number(e.target.value))}><option value={7}>7 days</option><option value={14}>14 days</option><option value={30}>30 days</option><option value={90}>90 days</option></select></label><button onClick={()=>void saveCustomChart()} disabled={!token||!chartName.trim()}>{editingChartId?"Update chart":"Save chart"}</button>{editingChartId&&<button type="button" onClick={()=>{setEditingChartId(null);setChartName("New contacts");setChartMetric("contacts_created");setChartType("bar");setChartDays(30);}}>Cancel edit</button>}<button type="button" onClick={()=>void loadAdvancedAnalytics()} disabled={!token}>Refresh charts</button></div>{chartMessage&&<p className="analytics-note">{chartMessage}</p>}{advancedError&&<p className="analytics-error">{advancedError}</p>}<div className="analytics-insight-grid">{customCharts.map(chart=>{const detail=customChartData[chart.chart_id];const maxValue=Math.max(1,...(detail?.series||[]).map(point=>point.value));const linePoints=(detail?.series||[]).map((point,index)=>{const x=detail!.series.length<=1?210:index/(detail!.series.length-1)*420;const y=145-(point.value/maxValue)*130;return x+","+y;}).join(" ");return <article className="analytics-panel" key={chart.chart_id}><div className="analytics-section-head"><div><h3>{chart.name}</h3><span>{chart.metric_label} · {chart.days} days · {chart.chart_type}</span></div><div className="analytics-controls"><button onClick={()=>editCustomChart(chart)}>Edit</button><button onClick={()=>void deleteCustomChart(chart)}>Delete</button></div></div>{!detail?<p className="analytics-empty">Chart data unavailable.</p>:chart.chart_type==="bar"?<div className="analytics-chart">{detail.series.map(point=><div className="analytics-day" key={point.date}><div className="analytics-bars"><i style={{height:Math.max(point.value?2:0,(point.value/maxValue)*140)+"px"}} title={point.value.toString()}/></div><small>{new Date(point.date+"T00:00:00Z").toLocaleDateString(undefined,{month:"short",day:"numeric",timeZone:"UTC"})}</small></div>)}</div>:chart.chart_type==="line"?<svg className="analytics-custom-line" viewBox="0 0 420 160" role="img" aria-label={chart.name+" line chart"}><polyline points={linePoints} fill="none" stroke="currentColor" strokeWidth="3" strokeLinejoin="round" strokeLinecap="round"/></svg>:<div className="analytics-pie-wrap"><div className="analytics-pie" style={{background:chartGradient(detail.series)}}/><div className="analytics-pie-legend">{detail.series.slice(-7).map(point=><span key={point.date}>{point.date}: {fmt(point.value)}</span>)}</div></div>}<p className="analytics-note">Total: {fmt((detail.series||[]).reduce((sum,point)=>sum+point.value,0))} · UTC</p></article>;})}</div>{customCharts.length===0&&<p className="analytics-empty">No custom charts saved yet. Choose a metric and chart type above.</p>}</section>
  <section className="analytics-panel analytics-export-panel"><h2>Share archived reports</h2><p>Create a revocable link to an archived CSV or PDF. The link is public to anyone who has it and expires no later than the archived file.</p><div className="analytics-controls"><label>Archived report<select value={shareDownloadId} onChange={e=>setShareDownloadId(e.target.value)}><option value="">Choose an archived report</option>{reportDownloads.map(item=><option key={item.download_id} value={item.download_id}>{item.file_name} · {item.downloaded_at?new Date(item.downloaded_at).toLocaleDateString():""}</option>)}</select></label><label>Link lifetime<select value={shareDays} onChange={e=>setShareDays(Number(e.target.value))}><option value={1}>1 day</option><option value={7}>7 days</option><option value={14}>14 days</option><option value={30}>30 days</option></select></label><button onClick={()=>void createReportShare()} disabled={!token||!shareDownloadId}>Create share link</button></div>{sharingMessage&&<p className="analytics-note">{sharingMessage}</p>}{sharedLink&&<p className="analytics-share-link"><a href={sharedLink} target="_blank" rel="noreferrer">{sharedLink}</a></p>}<div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Report</th><th>Created</th><th>Expires</th><th>Status</th><th>Action</th></tr></thead><tbody>{sharedReports.map(item=><tr key={item.share_id}><td>{item.file_name}</td><td>{item.created_at?new Date(item.created_at).toLocaleString():"—"}</td><td>{item.expires_at?new Date(item.expires_at).toLocaleString():"—"}</td><td>{item.revoked?"Revoked":item.expired?"Expired":"Active"}</td><td><button onClick={()=>void revokeReportShare(item)} disabled={item.revoked||item.expired}>Revoke</button></td></tr>)}</tbody></table>{sharedReports.length===0&&<p className="analytics-empty">No shared report links have been created.</p>}</div></section>
  <section className="analytics-panel analytics-export-panel"><div className="analytics-section-head"><div><h2>Scheduled delivery monitoring</h2><span>Worker heartbeat, queue lag, retries and failures. SMTP secrets are never displayed.</span></div><button onClick={()=>void loadAdvancedAnalytics()} disabled={!token}>Refresh monitor</button></div>{deliveryMonitor?<><div className="analytics-cards"><article><span>Worker</span><b>{deliveryMonitor.worker.healthy?"Healthy":"Not reporting"}</b><small>{deliveryMonitor.worker.age_seconds===null?"No heartbeat":deliveryMonitor.worker.age_seconds+"s ago"}</small></article><article><span>Due queue</span><b>{fmt(deliveryMonitor.queue.due_backlog)}</b><small>{fmt(deliveryMonitor.queue.lag_seconds)}s oldest lag</small></article><article><span>Schedules</span><b>{fmt(deliveryMonitor.schedules.enabled)}</b><small>{deliveryMonitor.schedules.paused} paused</small></article><article><span>Retrying / failed</span><b>{deliveryMonitor.schedules.retrying} / {deliveryMonitor.schedules.failed}</b><small>{deliveryMonitor.recent_failed_runs_7d} failed runs in 7 days</small></article></div><p className="analytics-note">SMTP configured: {deliveryMonitor.smtp_configured?"Yes":"No"} · Worker processed last poll: {deliveryMonitor.worker.processed_count} · Expired files removed last poll: {deliveryMonitor.worker.expired_files_count} · Last success: {deliveryMonitor.worker.last_success_at?new Date(deliveryMonitor.worker.last_success_at).toLocaleString():"—"} · {deliveryMonitor.queue.scan_truncated?"Queue count is a lower-bound sample.":"All due queue rows in the checked shards were counted."}</p>{deliveryMonitor.worker.last_error_code&&<p className="analytics-error">Worker error category: {deliveryMonitor.worker.last_error_code}</p>}</>:<p className="analytics-empty">Delivery monitor is unavailable. Confirm the report worker heartbeat migration and worker version are deployed.</p>}</section>
     <section className="analytics-panel analytics-export-panel">
    <div className="analytics-section-head"><div><h2>Alert analytics and SLA performance</h2><span>Rolling alert outcomes, response commitments and escalation delivery.</span></div><div className="analytics-controls"><select aria-label="Alert analytics range" value={alertAnalyticsDays} onChange={e=>setAlertAnalyticsDays(Number(e.target.value))}><option value={7}>7 days</option><option value={30}>30 days</option><option value={60}>60 days</option><option value={90}>90 days</option></select><button onClick={()=>void loadAlertData()} disabled={!token}>Refresh metrics</button></div></div>
    {alertAnalytics?<>
     <div className="analytics-cards"><article><span>Total alerts</span><b>{fmt(alertAnalytics.total_alerts)}</b><small>Last {alertAnalytics.days} days</small></article><article><span>Open</span><b>{fmt(alertAnalytics.status_counts.open||0)}</b><small>Currently unresolved</small></article><article><span>Acknowledged</span><b>{fmt(alertAnalytics.status_counts.acknowledged||0)}</b><small>Awaiting resolution</small></article><article><span>Resolved</span><b>{fmt(alertAnalytics.status_counts.resolved||0)}</b><small>Closed alerts</small></article><article><span>Acknowledgement SLA</span><b>{alertAnalytics.acknowledgement_sla.compliance_percent===null?"—":alertAnalytics.acknowledgement_sla.compliance_percent+"%"}</b><small>{alertAnalytics.acknowledgement_sla.met} met · {alertAnalytics.acknowledgement_sla.breached} breached</small></article><article><span>Resolution SLA</span><b>{alertAnalytics.resolution_sla.compliance_percent===null?"—":alertAnalytics.resolution_sla.compliance_percent+"%"}</b><small>{alertAnalytics.resolution_sla.met} met · {alertAnalytics.resolution_sla.breached} breached</small></article></div>
     <div className="analytics-insight-grid"><article className="analytics-panel"><h3>Acknowledgement compliance</h3><strong>{alertAnalytics.acknowledgement_sla.compliance_percent===null?"Not enough completed samples":alertAnalytics.acknowledgement_sla.compliance_percent+"%"}</strong><div className="analytics-progress-track"><i style={{width:Math.max(0,Math.min(100,alertAnalytics.acknowledgement_sla.compliance_percent||0))+"%"}}/></div><small>{fmt(alertAnalytics.acknowledgement_sla.met)} met · {fmt(alertAnalytics.acknowledgement_sla.breached)} breached · {fmt(alertAnalytics.acknowledgement_sla.pending)} pending</small><p className="analytics-note">Average {alertAnalytics.acknowledgement_sla.average_seconds===null?"—":fmt(alertAnalytics.acknowledgement_sla.average_seconds)+"s"} · P50 {alertAnalytics.acknowledgement_sla.p50_seconds===null?"—":fmt(alertAnalytics.acknowledgement_sla.p50_seconds)+"s"} · P90 {alertAnalytics.acknowledgement_sla.p90_seconds===null?"—":fmt(alertAnalytics.acknowledgement_sla.p90_seconds)+"s"}</p></article><article className="analytics-panel"><h3>Resolution compliance</h3><strong>{alertAnalytics.resolution_sla.compliance_percent===null?"Not enough completed samples":alertAnalytics.resolution_sla.compliance_percent+"%"}</strong><div className="analytics-progress-track"><i style={{width:Math.max(0,Math.min(100,alertAnalytics.resolution_sla.compliance_percent||0))+"%"}}/></div><small>{fmt(alertAnalytics.resolution_sla.met)} met · {fmt(alertAnalytics.resolution_sla.breached)} breached · {fmt(alertAnalytics.resolution_sla.pending)} pending</small><p className="analytics-note">Average {alertAnalytics.resolution_sla.average_seconds===null?"—":fmt(alertAnalytics.resolution_sla.average_seconds)+"s"} · P50 {alertAnalytics.resolution_sla.p50_seconds===null?"—":fmt(alertAnalytics.resolution_sla.p50_seconds)+"s"} · P90 {alertAnalytics.resolution_sla.p90_seconds===null?"—":fmt(alertAnalytics.resolution_sla.p90_seconds)+"s"}</p></article></div>
     <div className="analytics-section-head"><div><h3>Escalation performance</h3><span>Dispatch timing is measured from the configured escalation deadline.</span></div></div>
     <div className="analytics-cards"><article><span>Scheduled</span><b>{fmt(alertAnalytics.escalation.scheduled)}</b></article><article><span>Sent</span><b>{fmt(alertAnalytics.escalation.sent)}</b><small>{alertAnalytics.escalation.dispatch_on_time_percent===null?"No dispatched samples":alertAnalytics.escalation.dispatch_on_time_percent+"% within 60s"}</small></article><article><span>Cancelled</span><b>{fmt(alertAnalytics.escalation.cancelled_before_send)}</b></article><article><span>Pending</span><b>{fmt(alertAnalytics.escalation.pending)}</b></article><article><span>Overdue pending</span><b>{fmt(alertAnalytics.escalation.overdue_pending)}</b></article><article><span>Avg dispatch delay</span><b>{alertAnalytics.escalation.average_dispatch_delay_seconds===null?"—":fmt(alertAnalytics.escalation.average_dispatch_delay_seconds)+"s"}</b><small>p90 {alertAnalytics.escalation.p90_dispatch_delay_seconds===null?"—":fmt(alertAnalytics.escalation.p90_dispatch_delay_seconds)+"s"}</small></article></div>
     <p className="analytics-note">{alertAnalytics.note}{alertAnalytics.scan_truncated?" The monthly event sample reached its cap; totals are lower-bound values.":""}</p>
     <div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Day</th><th>Alerts</th><th>Acknowledged</th><th>Resolved</th><th>Escalated</th></tr></thead><tbody>{alertAnalytics.daily.slice(-14).map(day=><tr key={day.date}><td>{day.date}</td><td>{day.total}</td><td>{day.acknowledged}</td><td>{day.resolved}</td><td>{day.escalated}</td></tr>)}</tbody></table></div>
    </>:<p className="analytics-empty">Alert metrics are unavailable. Confirm the alert reporting migration.</p>}
   </section>
   <section className="analytics-panel analytics-export-panel">
    <div className="analytics-section-head"><div><h2>Alert audit report</h2><span>Append-only rule changes, alert state changes and escalation dispatches.</span></div><div className="analytics-controls"><button onClick={()=>void exportAlertXlsx()} disabled={!token||!startDate||!endDate}>Download executive XLSX</button><button onClick={()=>void loadAlertData()} disabled={!token}>Refresh audit</button></div></div>
    <div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Time</th><th>Action</th><th>Alert / rule</th><th>Actor</th><th>State</th><th>Details</th></tr></thead><tbody>{alertAuditRows.map(item=><tr key={item.audit_id}><td>{item.occurred_at?new Date(item.occurred_at).toLocaleString():"—"}</td><td>{item.action.replace(/_/g," ")}</td><td>{item.event_id?item.event_id.slice(0,8):"Rule "+(item.rule_id||"").slice(0,8)}</td><td>{item.actor_id?item.actor_id.slice(0,8):"System"}</td><td>{item.status||"—"}</td><td>{JSON.stringify(item.details||{})}</td></tr>)}</tbody></table>{alertAuditRows.length===0&&<p className="analytics-empty">No audit entries have been recorded for this period yet.</p>}</div>
   </section>
<section className="analytics-panel analytics-export-panel"><div className="analytics-section-head"><div><h2>Analytics alert rules</h2><span>Automatic alerts appear in Notifications for workspace owners; SMTP email is sent when configured.</span></div><button onClick={()=>void loadAlertData()} disabled={!token}>Refresh alerts</button></div><div className="analytics-controls"><label>Rule name<input value={alertName} onChange={e=>setAlertName(e.target.value)} maxLength={80}/></label><label>Alert type<select value={alertType} onChange={e=>setAlertType(e.target.value as "delivery_failure"|"queue_delay"|"metric_anomaly")}><option value="delivery_failure">Scheduled report delivery failure</option><option value="queue_delay">Report queue delay</option><option value="metric_anomaly">Unusual metric change</option></select></label>{alertType==="queue_delay"&&<label>Queue delay threshold (seconds)<input type="number" min={60} max={86400} value={alertQueueThreshold} onChange={e=>setAlertQueueThreshold(Number(e.target.value))}/></label>}{alertType==="metric_anomaly"&&<><label>Workspace metric<select value={alertMetric} onChange={e=>setAlertMetric(e.target.value as MetricKey)}>{keys.map(key=><option key={key} value={key}>{key.replace(/_/g," ")}</option>)}</select></label><label>Baseline days (3–30)<input type="number" min={3} max={30} value={alertBaselineDays} onChange={e=>setAlertBaselineDays(Number(e.target.value))}/></label><label>Change threshold (%)<input type="number" min={10} max={1000} value={alertThresholdPercent} onChange={e=>setAlertThresholdPercent(Number(e.target.value))}/></label><label>Direction<select value={alertDirection} onChange={e=>setAlertDirection(e.target.value as "any"|"increase"|"decrease")}><option value="any">Increase or decrease</option><option value="increase">Increase only</option><option value="decrease">Decrease only</option></select></label></>}<label>Cooldown (seconds)<input type="number" min={60} max={86400} value={alertCooldown} onChange={e=>setAlertCooldown(Number(e.target.value))}/></label><label>Acknowledgement SLA (seconds)<input type="number" min={60} max={604800} value={alertAckSla} onChange={e=>setAlertAckSla(Number(e.target.value))}/></label><label>Resolution SLA (seconds)<input type="number" min={60} max={604800} value={alertResolutionSla} onChange={e=>setAlertResolutionSla(Number(e.target.value))}/></label><div className="analytics-recipient-field"><strong>Notification recipients</strong><small>Choose active workspace members. No selection keeps the default: workspace owners.</small><div className="analytics-controls">{alertRecipients.map(member=><label key={member.user_id}><input type="checkbox" checked={alertNotificationUserIds.includes(member.user_id)} onChange={e=>setAlertNotificationUserIds(current=>e.target.checked?[...current,member.user_id]:current.filter(id=>id!==member.user_id))}/>{member.display_name||member.email} ({member.role})</label>)}</div></div><label>Escalate after seconds (0 disables)<input type="number" min={0} max={604800} step={60} value={alertEscalationAfter} onChange={e=>setAlertEscalationAfter(Number(e.target.value))}/></label>{alertEscalationAfter>0&&<div className="analytics-recipient-field"><strong>Escalation recipients</strong><small>No selection escalates to active workspace owners.</small><div className="analytics-controls">{alertRecipients.map(member=><label key={member.user_id}><input type="checkbox" checked={alertEscalationUserIds.includes(member.user_id)} onChange={e=>setAlertEscalationUserIds(current=>e.target.checked?[...current,member.user_id]:current.filter(id=>id!==member.user_id))}/>{member.display_name||member.email} ({member.role})</label>)}</div></div>}<button onClick={()=>void saveAlertRule()} disabled={!token||!alertName.trim()}>{editingAlertRuleId?"Save changes":"Create alert rule"}</button>{editingAlertRuleId&&<button type="button" onClick={cancelAlertEdit}>Cancel edit</button>}</div>{alertMessage&&<p className="analytics-note">{alertMessage}</p>}{alertError&&<p className="analytics-error">{alertError}</p>}<div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Rule</th><th>Condition</th><th>Status</th><th>Cooldown</th><th>Actions</th></tr></thead><tbody>{alertRules.map(rule=><tr key={rule.rule_id}><td>{rule.name}</td><td>{rule.alert_type==="delivery_failure"?"Any scheduled report failure":rule.alert_type==="queue_delay"?"Queue delay ≥ "+rule.config.threshold_seconds+"s":rule.config.metric+" changes ≥ "+rule.config.threshold_percent+"% vs "+rule.config.baseline_days+"-day baseline ("+rule.config.direction+")"}</td><td>{rule.enabled?"Enabled":"Paused"}</td><td>{rule.cooldown_seconds}s</td><td><div className="analytics-controls"><button onClick={()=>editAlertRule(rule)}>Edit</button><button onClick={()=>void toggleAlertRule(rule)}>{rule.enabled?"Pause":"Enable"}</button><button onClick={()=>void deleteAlertRule(rule)}>Delete</button></div></td></tr>)}</tbody></table>{alertRules.length===0&&!alertError&&<p className="analytics-empty">No analytics alert rules configured yet.</p>}</div><div className="analytics-section-head"><div><h3>Recent alert events</h3><span>Latest triggered conditions and notification channels.</span></div><button onClick={()=>void loadAlertData()} disabled={!token}>Refresh history</button></div><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Time</th><th>Rule</th><th>Alert</th><th>Severity</th><th>State</th><th>Observed</th><th>Channels</th><th>Actions</th></tr></thead><tbody>{alertEvents.map(event=><tr key={event.event_id}><td>{event.occurred_at?new Date(event.occurred_at).toLocaleString():"—"}</td><td>{event.rule_name}</td><td><strong>{event.title}</strong><small>{event.body}</small></td><td>{event.severity}</td><td>{event.status||"open"}{event.acknowledged_at&&<small>Acknowledged {new Date(event.acknowledged_at).toLocaleString()}</small>}{event.resolved_at&&<small>Resolved {new Date(event.resolved_at).toLocaleString()}</small>}{event.escalated_at&&<small>Escalated {new Date(event.escalated_at).toLocaleString()}</small>}</td><td>{event.observed_value||"—"}{event.threshold_value?" / "+event.threshold_value:""}</td><td>{event.delivery_channels||"in_app"}{event.escalation_channels&&<small>Escalation: {event.escalation_channels}</small>}</td><td><div className="analytics-controls">{(event.status||"open")==="open"&&<button onClick={()=>void changeAlertEvent(event,"acknowledge")}>Acknowledge</button>}{event.status!=="resolved"&&<button onClick={()=>void changeAlertEvent(event,"resolve")}>Resolve</button>}<button onClick={()=>void loadAlertEventAudit(event)}>Audit trail</button></div></td></tr>)}</tbody></table>{alertEvents.length===0&&!alertError&&<p className="analytics-empty">No alert events have fired yet.</p>}</div>{alertAuditEventId&&<div className="analytics-panel"><div className="analytics-section-head"><h3>Event audit timeline</h3><button onClick={()=>{setAlertAuditEventId(null);setAlertEventAudit([]);}}>Close</button></div>{alertAuditError&&<p className="analytics-error">{alertAuditError}</p>}<div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Time</th><th>Action</th><th>Actor</th><th>State</th><th>Details</th></tr></thead><tbody>{alertEventAudit.map(item=><tr key={item.audit_id}><td>{item.occurred_at?new Date(item.occurred_at).toLocaleString():"—"}</td><td>{item.action.replace(/_/g," ")}</td><td>{item.actor_id?item.actor_id.slice(0,8):"System"}</td><td>{item.status||"—"}</td><td>{JSON.stringify(item.details||{})}</td></tr>)}</tbody></table>{alertEventAudit.length===0&&<p className="analytics-empty">No audit entries for this event yet.</p>}</div></div>}</section>
  <section className="analytics-panel analytics-export-panel"><h2>Scheduled reports</h2><p>Owner-managed email delivery. Recipients must be active members of this workspace. Times use the selected IANA timezone; weekly schedules use the selected weekday and monthly schedules use the selected day (1–28).</p><div className="analytics-controls"><label>Report name<input value={scheduleName} onChange={e=>setScheduleName(e.target.value)} maxLength={100}/></label><label>Report<select value={scheduleType} onChange={e=>setScheduleType(e.target.value)}><option value="overview">Workspace activity</option><option value="campaign_delivery">Campaign delivery</option><option value="customer_lifecycle">Customer lifecycle</option><option value="alert_sla">Alert SLA management</option></select></label>{scheduleType==="alert_sla"&&<div className="analytics-recipient-field"><strong>Included management sections</strong><div className="analytics-controls">{[["summary","Summary"],["acknowledgement_sla","Acknowledgement SLA"],["resolution_sla","Resolution SLA"],["escalation_performance","Escalation performance"],["daily_trend","Daily trend"],["recent_events","Recent alerts"],["audit_log","Audit trail"]].map(([value,label])=><label key={value}><input type="checkbox" checked={alertReportSections.includes(value)} onChange={e=>setAlertReportSections(current=>e.target.checked?[...current,value]:current.filter(item=>item!==value))}/>{label}</label>)}</div></div>}<label>Frequency<select value={scheduleFrequency} onChange={e=>setScheduleFrequency(e.target.value)}><option value="daily">Daily</option><option value="weekly">Weekly</option><option value="monthly">Monthly</option></select></label><label>Local time<input type="time" value={scheduleTime} onChange={e=>setScheduleTime(e.target.value)}/></label><label>Timezone<input value={scheduleTimezone} onChange={e=>setScheduleTimezone(e.target.value)} placeholder="Asia/Kolkata"/></label>{scheduleFrequency==="weekly"&&<label>Weekday<select value={scheduleWeekday} onChange={e=>setScheduleWeekday(Number(e.target.value))}><option value={0}>Monday</option><option value={1}>Tuesday</option><option value={2}>Wednesday</option><option value={3}>Thursday</option><option value={4}>Friday</option><option value={5}>Saturday</option><option value={6}>Sunday</option></select></label>}{scheduleFrequency==="monthly"&&<label>Day of month<input type="number" min={1} max={28} value={scheduleMonthDay} onChange={e=>setScheduleMonthDay(Number(e.target.value))}/></label>}<label className="analytics-recipient-field">Workspace member emails (comma-separated)<input value={scheduleRecipients} onChange={e=>setScheduleRecipients(e.target.value)} placeholder={editingScheduleId?"Leave blank to keep current recipients":"person@example.com, teammate@example.com"}/></label><label>Max delivery attempts<input type="number" min={1} max={10} value={scheduleMaxAttempts} onChange={e=>setScheduleMaxAttempts(Number(e.target.value))}/></label><label>Retry base delay (seconds)<input type="number" min={30} max={3600} value={scheduleRetryDelay} onChange={e=>setScheduleRetryDelay(Number(e.target.value))}/></label><button onClick={()=>void createSchedule()} disabled={!token||!scheduleName.trim()||(!scheduleRecipients.trim()&&(!editingScheduleId||editingRecipientIds.length===0))}>{editingScheduleId?"Save changes":"Create schedule"}</button>{editingScheduleId&&<button type="button" onClick={cancelScheduleEdit}>Cancel edit</button>}</div>{scheduleMessage&&<p className="analytics-note">{scheduleMessage}</p>}<div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Report</th><th>Schedule</th><th>Timezone</th><th>Next run</th><th>Status</th><th>Delivery policy</th><th>Action</th></tr></thead><tbody>{schedules.map(s=><tr key={s.report_id}><td>{s.name}<small>{s.report_type.replace(/_/g," ")}</small></td><td>{s.frequency} · {s.local_time}</td><td>{s.timezone}</td><td>{s.next_run_at?new Date(s.next_run_at).toLocaleString():"—"}</td><td>{s.enabled?"Enabled":"Paused"}{s.last_status&&<small>{s.last_status}</small>}</td><td>{s.max_attempts} attempts · {s.retry_delay_seconds}s base</td><td><div className="analytics-controls"><button onClick={()=>void runScheduleNow(s)}>Run now</button><button onClick={()=>editSchedule(s)}>Edit</button><button onClick={()=>void toggleSchedule(s)}>{s.enabled?"Pause":"Enable"}</button><button onClick={()=>void deleteSchedule(s)}>Delete</button></div></td></tr>)}</tbody></table>{schedules.length===0&&<p className="analytics-empty">No scheduled reports yet. Workspace owners can create one above.</p>}</div></section>
  <section className="analytics-panel analytics-export-panel"><div className="analytics-section-head"><div><h2>Report execution history</h2><span>Recent scheduled report attempts, periods and delivery outcomes.</span></div><button onClick={()=>void loadReportHistory()} disabled={!token}>Refresh history</button></div>{historyError&&<p className="analytics-error">{historyError}</p>}<div className="analytics-controls"><label>Status<select value={runStatusFilter} onChange={e=>setRunStatusFilter(e.target.value)}><option value="">All statuses</option><option value="running">Running</option><option value="sent">Sent</option><option value="failed">Failed</option><option value="retrying">Retrying</option></select></label><label>Trigger<select value={runTriggerFilter} onChange={e=>setRunTriggerFilter(e.target.value)}><option value="">All triggers</option><option value="scheduled">Scheduled</option><option value="manual">Manual</option><option value="retry">Retry</option></select></label><button onClick={()=>void loadReportHistory()} disabled={!token}>Apply filters</button><button onClick={()=>void exportReportRuns()} disabled={!token}>Export filtered CSV</button></div><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Report</th><th>Trigger</th><th>Period</th><th>Started</th><th>Status</th><th>Attempt</th><th>Recipients</th><th>Error category</th><th>Recovery</th></tr></thead><tbody>{reportRuns.map(run=><tr key={run.run_id}><td>{run.report_name}<small>{run.report_type.replace(/_/g," ")}</small></td><td>{run.trigger_type}</td><td>{run.period_start||"—"} – {run.period_end||"—"}</td><td>{run.started_at?new Date(run.started_at).toLocaleString():"—"}</td><td>{run.status}</td><td>{run.attempt_count}</td><td>{run.recipient_count}</td><td>{run.error_code||"—"}</td><td>{run.status==="failed"?<button onClick={()=>void retryReportRun(run)} disabled={!run.started_at}>Retry this period</button>:"—"}</td></tr>)}</tbody></table>{reportRuns.length===0&&!historyError&&<p className="analytics-empty">No report attempts have been recorded yet.</p>}</div></section>
  <section className="analytics-panel analytics-export-panel"><h2>Report archive retention</h2><p>Generated files stay available for the configured number of days. Expiry cleanup runs in the analytics report worker.</p><div className="analytics-controls"><label>Keep generated reports for (1–365 days)<input type="number" min={1} max={365} value={reportRetentionDays} onChange={e=>setReportRetentionDays(Number(e.target.value))}/></label><button onClick={()=>void saveReportRetention()} disabled={!token||reportRetentionDays<1||reportRetentionDays>365}>Save retention</button></div></section>
  <section className="analytics-panel analytics-export-panel"><h2>Report download history</h2><p>Successfully generated CSV and PDF report files returned by VYTRON. This records the server-side download request, not confirmation that a browser saved the file.</p><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Generated</th><th>Report</th><th>Reporting period</th><th>File</th><th>Size</th><th>Expires</th><th>Requested by</th><th>Action</th></tr></thead><tbody>{reportDownloads.map(item=><tr key={item.download_id}><td>{item.downloaded_at?new Date(item.downloaded_at).toLocaleString():"—"}</td><td>{item.report_type.replace(/_/g," ")} ({item.file_format.toUpperCase()})</td><td>{item.period_start||"—"} – {item.period_end||"—"}</td><td>{item.file_name}</td><td>{(item.file_size_bytes/1024).toFixed(1)} KB</td><td>{item.expires_at?new Date(item.expires_at).toLocaleString():"—"}</td><td>{item.actor_id?item.actor_id.slice(0,8):"—"}</td><td><button onClick={()=>void redownloadReport(item)} disabled={!!item.expires_at&&new Date(item.expires_at).getTime()<=Date.now()}>Download again</button></td></tr>)}</tbody></table>{reportDownloads.length===0&&!historyError&&<p className="analytics-empty">No report downloads have been recorded yet.</p>}</div></section>
  <section className="analytics-panel analytics-export-panel"><h2>Delivery audit log</h2><p>Append-only delivery events. Recipient addresses and raw provider error messages are intentionally excluded.</p><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Time</th><th>Report ID</th><th>Event</th><th>Status</th><th>Attempt</th><th>Recipients</th><th>Error category</th></tr></thead><tbody>{reportAudit.map(event=><tr key={event.event_id}><td>{event.occurred_at?new Date(event.occurred_at).toLocaleString():"—"}</td><td><small>{event.report_id.slice(0,8)}</small></td><td>{event.event_type.replace(/_/g," ")}</td><td>{event.status}</td><td>{event.attempt_count}</td><td>{event.recipient_count}</td><td>{event.error_code||"—"}</td></tr>)}</tbody></table>{reportAudit.length===0&&!historyError&&<p className="analytics-empty">No delivery audit events have been recorded yet.</p>}</div></section>
  {error&&<p className="analytics-error">{error}</p>}
  {!token&&<p>Sign in to view workspace analytics.</p>}
  <section className="analytics-panel analytics-export-panel"><h2>Agent workload</h2><p>Recorded outbound message, task-creation and deal-creation actions by actor over the selected UTC window. This is an activity count, not a productivity score.</p>{agentWorkloadError&&<p className="analytics-error">{agentWorkloadError}</p>}{agentWorkload&&<><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Actor ID</th><th>Outbound messages</th><th>Tasks created</th><th>Deals created</th><th>Total actions</th></tr></thead><tbody>{agentWorkload.agents.map(agent=><tr key={agent.actor_id}><td><code>{agent.actor_id}</code></td><td>{fmt(agent.outbound_messages)}</td><td>{fmt(agent.tasks_created)}</td><td>{fmt(agent.deals_created)}</td><td><strong>{fmt(agent.total_actions)}</strong></td></tr>)}</tbody></table>{agentWorkload.agents.length===0&&<p className="analytics-empty">No attributable agent actions were recorded in this period.</p>}</div><p className="analytics-note">{agentWorkload.note} · {fmt(agentWorkload.scanned_events)} events scanned.</p></>}</section>
  <section className="analytics-panel analytics-export-panel"><h2>Revenue and pipeline snapshot</h2><p>Current CRM deal values grouped by currency. No currency conversion is performed; this is not accounting revenue or cash collected.</p>{revenueError&&<p className="analytics-error">{revenueError}</p>}{revenueData&&<><p className="analytics-note">As of {new Date(revenueData.as_of).toLocaleString()} · {fmt(revenueData.deal_count)} deals</p><div className="analytics-table-wrap"><table className="analytics-table"><thead><tr><th>Currency</th><th>Won deal value</th><th>Open pipeline</th><th>Lost deal value</th><th>Won / Open / Lost</th></tr></thead><tbody>{revenueData.currency_groups.map(item=><tr key={item.currency}><td>{item.currency}</td><td>{item.won_deal_value}</td><td>{item.open_pipeline_value}</td><td>{item.lost_deal_value}</td><td>{item.won_deal_count} / {item.open_deal_count} / {item.lost_deal_count}</td></tr>)}</tbody></table>{revenueData.currency_groups.length===0&&<p className="analytics-empty">No CRM deal values are available yet.</p>}</div><p className="analytics-note">{revenueData.note}{revenueData.skipped_invalid_values? " Invalid numeric deal values skipped: "+revenueData.skipped_invalid_values:""}</p></>}</section>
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

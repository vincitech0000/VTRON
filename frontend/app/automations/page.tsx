"use client";
import { apiFetch } from "../../lib/api";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, ArrowDown, Bell, Check, ChevronDown, CirclePlay, Clock3, GitBranch, Loader2, Plus, Save, Sparkles, Tag, Trash2, UserPlus, Workflow, Zap } from "lucide-react";

type Step = { type: "create_task" | "add_tag" | "send_notification" | "wait" | "condition"; [key: string]: unknown };
type Flow = { workflow_id: string; name: string; description?: string; status: string; trigger_type: string; trigger_config: Record<string, unknown>; steps: Step[]; version: number };
const API = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";
const triggers = [
  ["manual", "Run manually"], ["contact.created", "Contact created"], ["contact.updated", "Contact updated"],
  ["conversation.created", "New conversation"], ["conversation.resolved", "Conversation resolved"],
  ["deal.stage_changed", "Deal stage changed"], ["task.overdue", "Task becomes overdue"], ["scheduled", "Scheduled interval"],
] as const;
const stepTypes = [
  { type: "create_task", label: "Create task", icon: UserPlus, description: "Create a follow-up task" },
  { type: "add_tag", label: "Add tag", icon: Tag, description: "Apply a contact tag" },
  { type: "send_notification", label: "Send notification", icon: Bell, description: "Notify your team" },
  { type: "wait", label: "Wait", icon: Clock3, description: "Pause before the next step" },
  { type: "condition", label: "Condition", icon: GitBranch, description: "Branch based on contact or event data" },
] as const;

function stepLabel(step: Step) {
  if (step.type === "create_task") return String(step.title || "Create a follow-up task");
  if (step.type === "add_tag") return "Add tag: " + String(step.tag || "new tag");
  if (step.type === "send_notification") return String(step.message || "Send team notification");
  if (step.type === "wait") return "Wait " + String(step.seconds || 60) + " seconds";
  return "If " + String(step.field || "field") + " " + String(step.operator || "equals") + " " + String(step.value || "value");
}

export default function AutomationsPage() {
  const [items, setItems] = useState<Flow[]>([]);
  const [selected, setSelected] = useState<Flow | null>(null);
  const [name, setName] = useState("New workflow");
  const [description, setDescription] = useState("");
  const [trigger, setTrigger] = useState("contact.created");
  const [steps, setSteps] = useState<Step[]>([{ type: "create_task", title: "Follow up with contact" }]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");
  const [runs, setRuns] = useState<any[]>([]);
  const [isOwner, setIsOwner] = useState(false);
  const [scheduleIntervalMinutes, setScheduleIntervalMinutes] = useState("1440");

  const headers = useCallback(() => {
    const token = typeof window !== "undefined" ? localStorage.getItem("vytron_token") : null;
    return { "Content-Type": "application/json", ...(token ? { Authorization: "Bearer " + token } : {}) };
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await apiFetch(API + "/v1/workflows", { headers: headers(), cache: "no-store" });
      if (!response.ok) throw new Error(response.status === 401 ? "Sign in to load workflows." : "Could not load workflows (" + response.status + ").");
      const data = await response.json();
      setItems(data.items || []);
    } catch (error) { setNotice(error instanceof Error ? error.message : "Could not load workflows."); }
    finally { setLoading(false); }
  }, [headers]);

  useEffect(() => { void load(); void apiFetch(API + "/v1/auth/me", { headers: headers() }).then(r => r.ok ? r.json() : null).then(d => setIsOwner(d?.role === "owner")).catch(() => setIsOwner(false)); }, [load, headers]);

  const choose = (flow: Flow) => {
    setSelected(flow); setName(flow.name); setDescription(flow.description || ""); setTrigger(flow.trigger_type);
    setSteps(flow.steps || []); setScheduleIntervalMinutes(String(flow.trigger_config?.interval_minutes || 1440)); setNotice(""); setRuns([]);
    void apiFetch(API + "/v1/workflows/" + flow.workflow_id + "/runs", { headers: headers() })
      .then(r => r.ok ? r.json() : { items: [] }).then(d => setRuns(d.items || [])).catch(() => setRuns([]));
  };
  const fresh = () => { setSelected(null); setName("New workflow"); setDescription(""); setTrigger("contact.created"); setSteps([{ type: "create_task", title: "Follow up with contact" }]); setScheduleIntervalMinutes("1440"); setRuns([]); setNotice(""); };

  const save = async () => {
    setSaving(true); setNotice("");
    try {
      const body = { name, description, trigger_type: trigger, trigger_config: trigger === "scheduled" ? { interval_minutes: Number(scheduleIntervalMinutes) } : {}, steps };
      const response = await apiFetch(API + (selected ? "/v1/workflows/" + selected.workflow_id : "/v1/workflows"), {
        method: selected ? "PATCH" : "POST", headers: headers(), body: JSON.stringify(selected ? body : body),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || "Save failed.");
      setNotice("Workflow saved as draft."); await load();
      if (!selected && data.workflow_id) {
        const created = await apiFetch(API + "/v1/workflows/" + data.workflow_id, { headers: headers() }).then(r => r.json());
        choose(created);
      } else if (selected) {
        const refreshed = await apiFetch(API + "/v1/workflows/" + selected.workflow_id, { headers: headers() }).then(r => r.json());
        choose(refreshed);
      }
    } catch (error) { setNotice(error instanceof Error ? error.message : "Save failed."); }
    finally { setSaving(false); }
  };

  const action = async (verb: "publish" | "unpublish" | "run") => {
    if (!selected) return;
    setSaving(true); setNotice("");
    try {
      const response = await apiFetch(API + "/v1/workflows/" + selected.workflow_id + "/" + verb, { method: "POST", headers: headers(), body: verb === "run" ? "{}" : undefined });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || verb + " failed.");
      setNotice(verb === "run" ? "Run queued. A worker must be deployed to execute the steps." : "Workflow " + (verb === "publish" ? "published." : "moved to draft."));
      await load();
      const refreshed = await apiFetch(API + "/v1/workflows/" + selected.workflow_id, { headers: headers() }).then(r => r.json());
      choose(refreshed);
    } catch (error) { setNotice(error instanceof Error ? error.message : "Action failed."); }
    finally { setSaving(false); }
  };

  const controlRun = async (workflowId: string, runId: string, action: "pause" | "resume" | "cancel" | "retry") => {
    setSaving(true); setNotice("");
    try {
      const response = await apiFetch(API + "/v1/workflows/" + workflowId + "/runs/" + runId + "/" + action, { method: "POST", headers: headers() });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || action + " failed.");
      setNotice("Run " + (action === "retry" || action === "resume" ? "queued for " + action + "." : (action === "cancel" ? "cancelled." : "paused.")));
      const refreshed = await apiFetch(API + "/v1/workflows/" + workflowId + "/runs", { headers: headers() }).then(r => r.json());
      setRuns(refreshed.items || []);
    } catch (error) { setNotice(error instanceof Error ? error.message : "Run control failed."); }
    finally { setSaving(false); }
  };

  const addStep = (type: Step["type"]) => {
    const defaults: Record<Step["type"], Step> = {
      create_task: { type, title: "Follow up with contact" }, add_tag: { type, tag: "Interested" },
      send_notification: { type, message: "A workflow event occurred" }, wait: { type, seconds: 300 },
      condition: { type, field: "contact.status", operator: "equals", value: "new", rules: [] },
    };
    setSteps(current => [...current, defaults[type]]);
  };
  const updateStep = (index: number, patch: Record<string, unknown>) => setSteps(current => current.map((step, i) => i === index ? { ...step, ...patch } : step));
  const removeStep = (index: number) => setSteps(current => current.filter((_, i) => i !== index));
  const canEdit = !selected || selected.status !== "published";

  return <main className="min-h-screen bg-[#f6f7fb] text-slate-900">
    <div className="mx-auto max-w-[1440px] p-5 md:p-8">
      <header className="mb-7 flex flex-wrap items-center justify-between gap-4">
        <div><div className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-[.18em] text-indigo-600"><Workflow size={15}/> Automation studio</div><h1 className="text-3xl font-bold tracking-tight">Workflows</h1><div className="mt-2"><a className="text-sm font-semibold text-indigo-600 underline" href="/app/workflows/dead-letters">Open dead-letter queue and worker failures</a></div><p className="mt-1 text-sm text-slate-500">Build repeatable customer journeys across your workspace.</p></div>
        <button onClick={fresh} className="flex items-center gap-2 rounded-xl bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-indigo-700"><Plus size={16}/> New workflow</button>
      </header>
      {notice && <div className="mb-5 rounded-xl border border-indigo-100 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">{notice}</div>}
      <div className="grid gap-5 lg:grid-cols-[300px_minmax(0,1fr)]">
        <aside className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="mb-3 flex items-center justify-between"><h2 className="font-semibold">Your workflows</h2><span className="rounded-full bg-slate-100 px-2 py-1 text-xs text-slate-500">{items.length}</span></div>
          {loading ? <div className="flex items-center gap-2 py-8 text-sm text-slate-400"><Loader2 className="animate-spin" size={16}/> Loading...</div> : items.length === 0 ? <div className="rounded-xl bg-slate-50 p-4 text-sm text-slate-500">No workflows yet. Create your first automation.</div> : <div className="space-y-2">{items.map(flow => <button key={flow.workflow_id} onClick={() => choose(flow)} className={"w-full rounded-xl border p-3 text-left transition " + (selected?.workflow_id === flow.workflow_id ? "border-indigo-300 bg-indigo-50" : "border-slate-100 hover:border-slate-300 hover:bg-slate-50")}><div className="flex items-center justify-between gap-2"><span className="truncate text-sm font-semibold">{flow.name}</span><span className={"rounded-full px-2 py-0.5 text-[10px] font-semibold " + (flow.status === "published" ? "bg-emerald-100 text-emerald-700" : "bg-slate-100 text-slate-500")}>{flow.status}</span></div><p className="mt-1 text-xs text-slate-500">{triggers.find(t => t[0] === flow.trigger_type)?.[1] || flow.trigger_type} · {flow.steps?.length || 0} steps</p></button>)}</div>}
        </aside>
        <section className="min-w-0 rounded-2xl border border-slate-200 bg-white p-5 shadow-sm md:p-7">
          <div className="mb-6 flex flex-wrap items-start justify-between gap-3"><div><div className="flex items-center gap-2 text-sm font-semibold text-indigo-600"><Sparkles size={16}/> Workflow builder</div><p className="mt-1 text-xs text-slate-500">Define a trigger, add actions, then publish.</p></div>{selected && <span className="rounded-lg bg-slate-100 px-3 py-1.5 text-xs text-slate-600">Version {selected.version} · {selected.status}</span>}</div>
          {trigger === "scheduled" && <label className="mt-4 block text-sm font-medium">Run every (minutes; 15–43200)<input type="number" min={15} max={43200} value={scheduleIntervalMinutes} onChange={e => setScheduleIntervalMinutes(e.target.value)} disabled={!canEdit} className="mt-1.5 w-full rounded-xl border border-slate-200 px-3 py-2.5"/></label>}
          <div className="grid gap-4 md:grid-cols-2">
            <label className="block text-sm font-medium">Workflow name<input disabled={!canEdit} value={name} onChange={e => setName(e.target.value)} className="mt-1.5 w-full rounded-xl border border-slate-200 px-3 py-2.5 outline-none focus:border-indigo-400"/></label>
            <label className="block text-sm font-medium">Trigger<select disabled={!canEdit} value={trigger} onChange={e => setTrigger(e.target.value)} className="mt-1.5 w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5">{triggers.map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></label>
          </div>
          <label className="mt-4 block text-sm font-medium">Description<input disabled={!canEdit} value={description} onChange={e => setDescription(e.target.value)} placeholder="What should this workflow achieve?" className="mt-1.5 w-full rounded-xl border border-slate-200 px-3 py-2.5 outline-none focus:border-indigo-400"/></label>
          <div className="mx-auto mt-7 max-w-2xl">
            <div className="rounded-2xl border-2 border-indigo-200 bg-indigo-50/60 p-4"><div className="flex items-center gap-3"><div className="rounded-xl bg-indigo-600 p-2 text-white"><Zap size={18}/></div><div className="min-w-0 flex-1"><div className="text-[11px] font-bold uppercase tracking-wider text-indigo-600">Trigger</div><div className="font-semibold">{triggers.find(t => t[0] === trigger)?.[1]}</div></div><span className="rounded-full bg-white px-2 py-1 text-[10px] text-indigo-600">When</span></div></div>
            <div className="flex justify-center py-2"><ArrowDown className="text-slate-300" size={20}/></div>
            {steps.map((step,index) => {
              const meta = stepTypes.find(t => t.type === step.type)!; const Icon = meta.icon;
              const field = step.type === "create_task" ? "title" : step.type === "add_tag" ? "tag" : step.type === "send_notification" ? "message" : step.type === "wait" ? "seconds" : "field";
              const value = step[field] ?? "";
              return <div key={index}><div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm"><div className="mb-3 flex items-center gap-3"><div className="rounded-xl bg-slate-100 p-2 text-slate-600"><Icon size={17}/></div><div className="min-w-0 flex-1"><div className="text-[11px] font-bold uppercase tracking-wider text-slate-400">Step {index+1} · {meta.label}</div><div className="text-sm font-semibold">{stepLabel(step)}</div></div>{canEdit && <button aria-label="Remove step" onClick={() => removeStep(index)} className="rounded-lg p-2 text-slate-400 hover:bg-red-50 hover:text-red-600"><Trash2 size={16}/></button>}</div>
                {canEdit && <div className="grid gap-2 sm:grid-cols-2"><input type={step.type === "wait" ? "number" : "text"} min={step.type === "wait" ? 1 : undefined} max={step.type === "wait" ? 2592000 : undefined} value={String(value)} onChange={e => updateStep(index,{[field]:step.type === "wait" ? Number(e.target.value) : e.target.value})} className="rounded-lg border border-slate-200 px-3 py-2 text-sm outline-none focus:border-indigo-400" placeholder={meta.description}/>{step.type === "condition" && <><select value={String(step.operator || "equals")} onChange={e=>updateStep(index,{operator:e.target.value})} className="rounded-lg border border-slate-200 px-3 py-2 text-sm"><option value="equals">equals</option><option value="not_equals">does not equal</option><option value="contains">contains</option><option value="exists">exists</option></select><input value={String(step.value || "")} onChange={e=>updateStep(index,{value:e.target.value})} placeholder="Compare value" className="rounded-lg border border-slate-200 px-3 py-2 text-sm"/></>}</div>}
              </div><div className="flex justify-center py-2"><ArrowDown className="text-slate-300" size={20}/></div></div>;
            })}
            {canEdit && <div className="rounded-2xl border border-dashed border-slate-300 bg-slate-50 p-4"><div className="mb-3 text-xs font-semibold uppercase tracking-wider text-slate-500">Add an action</div><div className="grid gap-2 sm:grid-cols-2">{stepTypes.map(meta => {const Icon=meta.icon;return <button key={meta.type} onClick={()=>addStep(meta.type)} className="flex items-center gap-3 rounded-xl border border-slate-200 bg-white p-3 text-left hover:border-indigo-300 hover:bg-indigo-50"><Icon size={17} className="text-indigo-600"/><span><b className="block text-sm">{meta.label}</b><small className="text-xs text-slate-500">{meta.description}</small></span><Plus size={15} className="ml-auto text-slate-400"/></button>})}</div></div>}
            <div className="mt-5 flex flex-wrap gap-2"><button disabled={saving || !canEdit || name.trim().length<2 || steps.length===0} onClick={save} className="flex items-center gap-2 rounded-xl bg-indigo-600 px-4 py-2.5 text-sm font-semibold text-white disabled:opacity-40"><Save size={16}/>{saving?"Saving...":"Save draft"}</button>{selected && selected.status !== "published" && <button disabled={saving} onClick={()=>void action("publish")} className="flex items-center gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm font-semibold text-emerald-700"><Check size={16}/> Publish</button>}{selected && selected.status === "published" && <><button disabled={saving} onClick={()=>void action("unpublish")} className="rounded-xl border border-slate-200 px-4 py-2.5 text-sm font-semibold">Unpublish</button><button disabled={saving} onClick={()=>void action("run")} className="flex items-center gap-2 rounded-xl bg-slate-900 px-4 py-2.5 text-sm font-semibold text-white"><CirclePlay size={16}/> Run now</button></>}</div>
          </div>
          {selected && <div className="mt-8 border-t border-slate-100 pt-5"><div className="mb-3 flex items-center gap-2 font-semibold"><Activity size={16}/> Recent runs</div>{runs.length===0?<p className="text-sm text-slate-500">No runs recorded yet.</p>:<div className="space-y-2">{runs.map(run=><div key={run.run_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 px-3 py-2 text-xs"><span className="font-medium">{run.trigger_source} · {run.run_id.slice(0,8)}</span><span className="text-slate-500">{run.status} · {run.started_at}</span>{isOwner&&<span className="flex flex-wrap gap-1">{["queued","running","waiting"].includes(run.status)&&<button disabled={saving} onClick={()=>void controlRun(selected.workflow_id,run.run_id,"pause")} className="rounded border px-2 py-1">Pause</button>}{run.status==="paused"&&<button disabled={saving} onClick={()=>void controlRun(selected.workflow_id,run.run_id,"resume")} className="rounded border px-2 py-1">Resume</button>}{run.status==="failed"&&<button disabled={saving} onClick={()=>void controlRun(selected.workflow_id,run.run_id,"retry")} className="rounded border px-2 py-1">Retry</button>}{!["completed","failed","cancelled"].includes(run.status)&&<button disabled={saving} onClick={()=>void controlRun(selected.workflow_id,run.run_id,"cancel")} className="rounded border px-2 py-1 text-red-700">Cancel</button>}</span>}</div>)}</div>}</div>}
          <p className="mt-6 rounded-xl bg-amber-50 px-4 py-3 text-xs leading-5 text-amber-800">Execution note: workflow definitions, publishing and run queuing are connected to the API. The Kafka-backed worker executes actions, waits and conditional branches. Run controls are owner-only and take effect between steps; queued runs are never reported as completed.</p>
        </section>
      </div>
    </div>
  </main>;
}

#!/usr/bin/env python3
"""Syntax and security-shape validation for the VYTRON K3s deployment bundle."""
from pathlib import Path
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1] / "deploy" / "k8s" / "production"
errors = []
documents = {}

for path in sorted(ROOT.glob("*.yaml")):
    try:
        docs = [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]
    except Exception as exc:
        errors.append(f"{path.name}: YAML parse failed ({type(exc).__name__})")
        continue
    documents[path.name] = docs
    for index, doc in enumerate(docs, start=1):
        if path.name == "kustomization.yaml":
            if doc.get("kind") != "Kustomization":
                errors.append("kustomization.yaml: missing Kustomization kind")
            continue
        for field in ("apiVersion", "kind", "metadata"):
            if field not in doc:
                errors.append(f"{path.name} document {index}: missing {field}")
        if isinstance(doc.get("metadata"), dict) and not doc["metadata"].get("name"):
            errors.append(f"{path.name} document {index}: missing metadata.name")
        if doc.get("kind") == "Deployment":
            template = doc.get("spec", {}).get("template", {}).get("spec", {})
            pod_security = template.get("securityContext", {})
            if pod_security.get("runAsNonRoot") is not True:
                errors.append(f"{path.name}/{doc['metadata'].get('name')}: pod must run non-root")
            if template.get("automountServiceAccountToken") is not False:
                errors.append(f"{path.name}/{doc['metadata'].get('name')}: service-account token automount must be disabled")
            for container in template.get("containers", []):
                security = container.get("securityContext", {})
                if security.get("allowPrivilegeEscalation") is not False:
                    errors.append(f"{path.name}/{doc['metadata'].get('name')}: privilege escalation must be disabled")
                if "ALL" not in security.get("capabilities", {}).get("drop", []):
                    errors.append(f"{path.name}/{doc['metadata'].get('name')}: all Linux capabilities must be dropped")
                if container.get("imagePullPolicy") != "IfNotPresent":
                    errors.append(f"{path.name}/{doc['metadata'].get('name')}: use immutable image references")
        if doc.get("kind") == "Service" and doc.get("spec", {}).get("type", "ClusterIP") != "ClusterIP":
            errors.append(f"{path.name}/{doc['metadata'].get('name')}: application Services must stay ClusterIP")
        if doc.get("kind") == "Ingress" and doc.get("metadata", {}).get("name") == "vytron-app":
            paths = {
                item.get("path"): item.get("backend", {}).get("service", {}).get("name")
                for rule in doc.get("spec", {}).get("rules", [])
                for item in rule.get("http", {}).get("paths", [])
            }
            if paths.get("/v1") != "vytron-api" or paths.get("/app") != "vytron-frontend":
                errors.append("ingress.yaml: /v1 and /app must route to API and frontend Services")

kustomization = documents.get("kustomization.yaml", [{}])[0]
for resource in kustomization.get("resources", []):
    if not (ROOT / resource).exists():
        errors.append(f"kustomization.yaml references missing resource: {resource}")
if "ingress.yaml" in kustomization.get("resources", []):
    errors.append("ingress must be applied only after the production preflight Job")
if "campaign-sender.example.yaml" in kustomization.get("resources", []):
    errors.append("optional campaign sender must not be in the default Kustomize apply")

if errors:
    print("\n".join(f"FAIL: {error}" for error in errors))
    sys.exit(1)
print(f"PASS: {sum(len(value) for value in documents.values())} YAML documents parsed; K3s security and staged-ingress checks passed.")

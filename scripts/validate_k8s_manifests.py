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
        if doc.get("kind") in {"Deployment", "StatefulSet"}:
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
        if doc.get("kind") == "Service":
            service_name = doc["metadata"].get("name")
            service_spec = doc.get("spec", {})
            service_type = service_spec.get("type", "ClusterIP")
            if service_type != "ClusterIP":
                if service_name != "stalwart-mail" or service_type != "LoadBalancer":
                    errors.append(f"{path.name}/{service_name}: only the Stalwart mail L4 Service may use LoadBalancer")
                elif service_spec.get("externalTrafficPolicy") != "Local":
                    errors.append("stalwart-mail: externalTrafficPolicy must be Local to preserve mail client IPs")
                elif {item.get("port") for item in service_spec.get("ports", [])} != {25, 465, 993}:
                    errors.append("stalwart-mail: expose only SMTP/25, Submission/465 and IMAPS/993")
            if service_name in {"vytron-api", "vytron-frontend", "stalwart-web"} and service_type != "ClusterIP":
                errors.append(f"{path.name}/{service_name}: web/application Services must stay ClusterIP")
            if service_name == "stalwart-headless" and service_spec.get("clusterIP") != "None":
                errors.append("stalwart-headless: StatefulSet governing Service must be headless")
        if doc.get("kind") == "ServersTransport" and doc["metadata"].get("name") == "stalwart-upstream":
            transport = doc.get("spec", {})
            if transport.get("serverName") != "mail.example.com" or transport.get("insecureSkipVerify") is True:
                errors.append("stalwart-upstream: TLS must verify the Stalwart hostname and certificate")
        if doc.get("kind") == "StatefulSet" and doc["metadata"].get("name") == "stalwart":
            pod = doc.get("spec", {}).get("template", {}).get("spec", {})
            security = pod.get("securityContext", {})
            if security.get("runAsUser") != 2000 or security.get("runAsGroup") != 2000:
                errors.append("stalwart: must run as upstream unprivileged UID/GID 2000")
            if doc.get("spec", {}).get("serviceName") != "stalwart-headless":
                errors.append("stalwart: StatefulSet must use its headless governing Service")
            containers = pod.get("containers", [])
            if len(containers) != 1:
                errors.append("stalwart: expected exactly one server container")
            else:
                caps = containers[0].get("securityContext", {}).get("capabilities", {})
                if "NET_BIND_SERVICE" not in caps.get("add", []):
                    errors.append("stalwart: NET_BIND_SERVICE is required for privileged mail listener ports")
                if containers[0].get("ports") is None or not any(port.get("containerPort") == 443 for port in containers[0]["ports"]):
                    errors.append("stalwart: HTTPS listener port 443 is required for Web/JMAP")
                mounts = {item.get("mountPath") for item in containers[0].get("volumeMounts", [])}
                if not {"/etc/stalwart", "/var/lib/stalwart"}.issubset(mounts):
                    errors.append("stalwart: config and mail data must use persistent volumes")
            claims = {item.get("metadata", {}).get("name") for item in doc.get("spec", {}).get("volumeClaimTemplates", [])}
            if not {"stalwart-etc", "stalwart-data"}.issubset(claims):
                errors.append("stalwart: both configuration and mail data PVCs are required")
            if doc.get("spec", {}).get("persistentVolumeClaimRetentionPolicy", {}).get("whenDeleted") != "Retain":
                errors.append("stalwart: PVCs must be retained when StatefulSet is deleted")
        if doc.get("kind") == "Ingress" and doc.get("metadata", {}).get("name") == "stalwart-web":
            hosts = [rule.get("host") for rule in doc.get("spec", {}).get("rules", [])]
            tls = doc.get("spec", {}).get("tls", [])
            paths = [
                item
                for rule in doc.get("spec", {}).get("rules", [])
                for item in rule.get("http", {}).get("paths", [])
            ]
            if "mail.example.com" not in hosts:
                errors.append("stalwart-web ingress must route mail.example.com")
            if not any("mail.example.com" in item.get("hosts", []) and item.get("secretName") == "vytron-mail-tls" for item in tls):
                errors.append("stalwart-web ingress must use the dedicated vytron-mail-tls Secret")
            if not any(item.get("backend", {}).get("service", {}).get("name") == "stalwart-web" and item.get("backend", {}).get("service", {}).get("port", {}).get("number") == 443 for item in paths):
                errors.append("stalwart-web ingress must route to the private Stalwart HTTPS Service on 443")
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
stalwart_web = next((doc for doc in documents.get("stalwart.yaml", []) if doc.get("kind") == "Service" and doc.get("metadata", {}).get("name") == "stalwart-web"), {})
if stalwart_web.get("metadata", {}).get("annotations", {}).get("traefik.ingress.kubernetes.io/service.serversscheme") != "https":
    errors.append("stalwart-web Service must use HTTPS to the Stalwart backend")
if stalwart_web.get("metadata", {}).get("annotations", {}).get("traefik.ingress.kubernetes.io/service.serverstransport") != "vytron-stalwart-upstream@kubernetescrd":
    errors.append("stalwart-web Service must use the hostname-validating ServersTransport")
if "stalwart.yaml" not in kustomization.get("resources", []):
    errors.append("kustomization.yaml must include the bundled Stalwart StatefulSet and Services")
if "ingress.yaml" in kustomization.get("resources", []):
    errors.append("ingress must be applied only after the production preflight Job")
if "campaign-sender.example.yaml" in kustomization.get("resources", []):
    errors.append("optional campaign sender must not be in the default Kustomize apply")

if errors:
    print("\n".join(f"FAIL: {error}" for error in errors))
    sys.exit(1)
print(f"PASS: {sum(len(value) for value in documents.values())} YAML documents parsed; K3s security and staged-ingress checks passed.")

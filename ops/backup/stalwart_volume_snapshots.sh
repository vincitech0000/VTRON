#!/usr/bin/env bash
# Coordinated, application-consistent Stalwart PVC snapshots for K3s.
set -Eeuo pipefail

: "${VYTRON_NAMESPACE:=vytron}"
: "${STALWART_VOLUME_SNAPSHOT_CLASS:?Set STALWART_VOLUME_SNAPSHOT_CLASS to a tested CSI VolumeSnapshotClass}"
: "${CONFIRM_STALWART_DOWNTIME:?Set CONFIRM_STALWART_DOWNTIME=YES to acknowledge brief mail downtime}"
[[ "$CONFIRM_STALWART_DOWNTIME" == "YES" ]] || { echo "Set CONFIRM_STALWART_DOWNTIME=YES" >&2; exit 2; }

for command in kubectl date; do command -v "$command" >/dev/null || { echo "Missing command: $command" >&2; exit 1; }; done
kubectl get crd volumesnapshots.snapshot.storage.k8s.io >/dev/null
kubectl get volumesnapshotclass "$STALWART_VOLUME_SNAPSHOT_CLASS" >/dev/null
kubectl -n "$VYTRON_NAMESPACE" get pvc stalwart-etc-stalwart-0 stalwart-data-stalwart-0 >/dev/null

REPLICAS="$(kubectl -n "$VYTRON_NAMESPACE" get statefulset stalwart -o jsonpath='{.spec.replicas}')"
[[ "$REPLICAS" == "1" ]] || { echo "Expected stalwart StatefulSet replicas=1; found $REPLICAS" >&2; exit 1; }
kubectl -n "$VYTRON_NAMESPACE" wait --for=condition=Ready pod/stalwart-0 --timeout=300s

UTC="$(date -u +%Y%m%dT%H%M%SZ)"
ETC_SNAPSHOT="stalwart-etc-$UTC"
DATA_SNAPSHOT="stalwart-data-$UTC"
SCALED_DOWN=0
restart_stalwart() {
  if [[ "$SCALED_DOWN" == "1" ]]; then
    echo "Restarting Stalwart StatefulSet..."
    kubectl -n "$VYTRON_NAMESPACE" scale statefulset/stalwart --replicas=1
    kubectl -n "$VYTRON_NAMESPACE" rollout status statefulset/stalwart --timeout=10m
    SCALED_DOWN=0
  fi
}
trap restart_stalwart EXIT

echo "Stopping Stalwart briefly for a coordinated, application-consistent snapshot..."
SCALED_DOWN=1
kubectl -n "$VYTRON_NAMESPACE" scale statefulset/stalwart --replicas=0
kubectl -n "$VYTRON_NAMESPACE" wait --for=delete pod/stalwart-0 --timeout=300s

create_snapshot() {
  local name="$1" pvc="$2"
  kubectl -n "$VYTRON_NAMESPACE" create -f - <<EOF
apiVersion: snapshot.storage.k8s.io/v1
kind: VolumeSnapshot
metadata:
  name: $name
  namespace: $VYTRON_NAMESPACE
  labels:
    app.kubernetes.io/part-of: vytron
    app.kubernetes.io/component: stalwart-backup
spec:
  volumeSnapshotClassName: $STALWART_VOLUME_SNAPSHOT_CLASS
  source:
    persistentVolumeClaimName: $pvc
EOF
}

wait_snapshot() {
  local name="$1"
  kubectl -n "$VYTRON_NAMESPACE" wait --for=jsonpath='{.status.readyToUse}'=true "volumesnapshot/$name" --timeout=30m
}

create_snapshot "$ETC_SNAPSHOT" stalwart-etc-stalwart-0
create_snapshot "$DATA_SNAPSHOT" stalwart-data-stalwart-0
# Snapshot objects are created against the stopped, consistent PVCs. Restore
# mail service before waiting on potentially slow backend snapshot completion.
restart_stalwart
wait_snapshot "$ETC_SNAPSHOT"
wait_snapshot "$DATA_SNAPSHOT"
echo "Both snapshots are ReadyToUse: $ETC_SNAPSHOT $DATA_SNAPSHOT"
echo "Snapshot objects are retained; apply your CSI provider's off-cluster copy/retention policy."

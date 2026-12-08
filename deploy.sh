#!/usr/bin/env bash
# Provisions BigQuery tables from the code's schema registry, then builds and
# deploys the workbench to Cloud Run.
#
# Every setting can be overridden from the environment, e.g.:
#   PROJECT_ID=my-proj ANALYSIS_PROFILE=netsuite ./deploy.sh
#
# Upgrading a deployment made before the generic rename? Keep the old resources:
#   DATASET_NAME=netsuite_benchmarking SERVICE_NAME=deterministic-grader-agent \
#   IMAGE_URI=gcr.io/<project>/deterministic-grader:latest ANALYSIS_PROFILE=netsuite ./deploy.sh
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-chayan-genai-bb}"
LOCATION="${LOCATION:-us-central1}"
DATASET_NAME="${DATASET_NAME:-log_analysis_benchmarking}"
SERVICE_NAME="${SERVICE_NAME:-log-analysis-workbench}"
IMAGE_URI="${IMAGE_URI:-gcr.io/${PROJECT_ID}/log-analysis-workbench:latest}"
ANALYSIS_PROFILE="${ANALYSIS_PROFILE:-generic}"
# Secure by default: require IAM-authenticated invokers unless explicitly opted out.
ALLOW_UNAUTHENTICATED="${ALLOW_UNAUTHENTICATED:-false}"
PYTHON="${PYTHON:-python3}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"
SCHEMA_DIR="$(mktemp -d)"
trap 'rm -rf "${SCHEMA_DIR}"' EXIT

echo "=========================================================="
echo " Deploying Log Analysis Benchmarking Workbench"
echo " project=${PROJECT_ID} region=${LOCATION} service=${SERVICE_NAME} profile=${ANALYSIS_PROFILE}"
echo "=========================================================="

echo "[1/3] Provisioning BigQuery dataset and tables..."
# Idempotent: only create what does not exist yet (never --force over live data).
if ! bq --project_id="${PROJECT_ID}" show --dataset "${PROJECT_ID}:${DATASET_NAME}" >/dev/null 2>&1; then
  bq --project_id="${PROJECT_ID}" mk --dataset --location="${LOCATION}" "${PROJECT_ID}:${DATASET_NAME}"
fi
for table in telemetry_spans evaluation_results; do
  "${PYTHON}" -m backend.db.bigquery_schemas "${table}" > "${SCHEMA_DIR}/${table}.json"
  if bq --project_id="${PROJECT_ID}" show "${PROJECT_ID}:${DATASET_NAME}.${table}" >/dev/null 2>&1; then
    echo "  table ${DATASET_NAME}.${table} already exists; leaving it unchanged"
  else
    bq --project_id="${PROJECT_ID}" mk --table \
      "${PROJECT_ID}:${DATASET_NAME}.${table}" "${SCHEMA_DIR}/${table}.json"
    echo "  created ${DATASET_NAME}.${table}"
  fi
done

echo "[2/3] Building container image..."
# `gcloud builds submit --tag` requires a file literally named "Dockerfile";
# this repo uses Dockerfile.cloudrun, so pass it explicitly via a build config.
cat > "${SCHEMA_DIR}/cloudbuild.yaml" <<EOF
steps:
- name: gcr.io/cloud-builders/docker
  args: ["build", "-f", "Dockerfile.cloudrun", "-t", "${IMAGE_URI}", "."]
images: ["${IMAGE_URI}"]
EOF
gcloud builds submit --project="${PROJECT_ID}" --timeout=15m \
  --config="${SCHEMA_DIR}/cloudbuild.yaml" .

echo "[3/3] Deploying to Cloud Run..."
if [[ "${ALLOW_UNAUTHENTICATED}" == "true" ]]; then
  AUTH_FLAG="--allow-unauthenticated"
else
  AUTH_FLAG="--no-allow-unauthenticated"
fi
gcloud run deploy "${SERVICE_NAME}" \
  --image="${IMAGE_URI}" \
  --region="${LOCATION}" \
  --project="${PROJECT_ID}" \
  "${AUTH_FLAG}" \
  --memory=2Gi \
  --cpu=2 \
  --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${LOCATION},GOOGLE_GENAI_USE_VERTEXAI=true,ANALYSIS_PROFILE=${ANALYSIS_PROFILE},BIGQUERY_DATASET=${DATASET_NAME}"

echo "Deployment complete."

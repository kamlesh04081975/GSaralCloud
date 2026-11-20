#!/usr/bin/env bash
# Build the application image and push it to ECR.
# Runs before the cluster exists, so a build failure costs nothing.
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$(dirname "$0")/.."

echo "── Ensuring ECR repository ──"
aws ecr describe-repositories --repository-names "$ECR_REPO" --region "$AWS_REGION" >/dev/null 2>&1 || \
aws ecr create-repository \
  --repository-name "$ECR_REPO" \
  --region "$AWS_REGION" \
  --image-scanning-configuration scanOnPush=true \
  --encryption-configuration encryptionType=AES256 >/dev/null
echo "  ${ECR_URI}"

# Keep the last 10 images so the registry does not grow without bound.
aws ecr put-lifecycle-policy \
  --repository-name "$ECR_REPO" --region "$AWS_REGION" \
  --lifecycle-policy-text '{"rules":[{"rulePriority":1,"description":"keep last 10","selection":{"tagStatus":"any","countType":"imageCountMoreThan","countNumber":10},"action":{"type":"expire"}}]}' \
  >/dev/null 2>&1 || true

echo "── Authenticating Docker to ECR ──"
aws ecr get-login-password --region "$AWS_REGION" \
  | docker login --username AWS --password-stdin "${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

echo "── Building (linux/amd64) ──"
# --platform matters: an image built on an Apple Silicon Mac defaults to
# arm64 and will CrashLoopBackOff on x86 nodes with "exec format error".
docker build --platform linux/amd64 -t "${ECR_REPO}:${IMAGE_TAG}" .

docker tag "${ECR_REPO}:${IMAGE_TAG}" "$IMAGE_URI"
docker tag "${ECR_REPO}:${IMAGE_TAG}" "${ECR_URI}:latest"

echo "── Pushing ──"
docker push "$IMAGE_URI"
docker push "${ECR_URI}:latest"

echo
echo "Pushed ${IMAGE_URI}"
echo "Next: ./scripts/02-create-cluster.sh"

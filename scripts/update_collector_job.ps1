# Points the cloud collector job at the code the web app is running now.
#
# Why: a push rebuilds and redeploys the web app automatically, but the collector job keeps the image it
# was created with. Run this after a push that changes the collector, once the new build is live.
#
# From the repo folder:
#   powershell -ExecutionPolicy Bypass -File scripts\update_collector_job.ps1

param(
    [string]$Region = "us-east1",
    [string]$Service = "advantagelab-git",
    [string]$Job = "collector"
)

$image = gcloud run services describe $Service --region=$Region --format="value(spec.template.spec.containers[0].image)"
if (-not $image) { Write-Host "Could not find the image of service $Service."; exit 1 }
$current = gcloud run jobs describe $Job --region=$Region --format="value(spec.template.spec.template.spec.containers[0].image)"
if ($current -eq $image) { Write-Host "The collector job already runs the latest image:`n  $image"; exit 0 }

Write-Host "Updating the collector job to:`n  $image"
gcloud run jobs update $Job --region=$Region --image=$image

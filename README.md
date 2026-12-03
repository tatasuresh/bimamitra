# Bima Mitra: Boliye. Dikhaiye. Samjhiye.

Voice-first rural two-wheeler claims. Installable PWA + Gemini Live agent (ADK) + adjuster console.

## Run on your computer
1. Install the Google Cloud CLI, then sign in: `gcloud auth application-default login`
2. Set the project: `gcloud auth application-default set-quota-project project-ef0e4404-1f71-4db8-bbd`
3. Turn on Vertex AI: `gcloud services enable aiplatform.googleapis.com --project project-ef0e4404-1f71-4db8-bbd`
4. From this folder: `.venv\Scripts\python -m uvicorn app.main:app --port 8090`
5. Phone app: http://localhost:8090 (add `?new` to start fresh). Console: http://localhost:8090/console (key is in `.env`).

Demo customer (fictional): vehicle UP32XX1001, phone last four 4321. Lapsed policy: UP32XX1002, 5678.

Microphone and camera need https or localhost, so to test on a real phone deploy first.

## Deploy to Cloud Run (Mumbai)
```
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com
gcloud secrets create bimamitra-console-key --data-file=YOUR_KEY_FILE
gcloud run deploy bimamitra --source . --region asia-south1 --allow-unauthenticated --max-instances 1 --timeout 900 ^
  --set-env-vars GOOGLE_CLOUD_PROJECT=project-ef0e4404-1f71-4db8-bbd,LIVE_LOCATION=asia-south1,FLASH_LOCATION=global ^
  --set-secrets CONSOLE_KEY=bimamitra-console-key:latest
```
The service account needs Vertex AI User and Secret Manager Secret Accessor.
One instance, because the demo database is a local file that resets on restart. Production: Cloud SQL and Cloud Storage.
Live voice and embeddings run in Mumbai (`asia-south1`), checked 3 Dec 2026. Gemini Flash (photo checks) is called through the global endpoint.

## Safety rules enforced in code (not prompts)
- A claim is saved only for the exact facts read back, after the customer heard them and then clearly said yes.
- No phone-reported claim is auto-approved; the AI has no reject tool; a human rejection needs a real clause.
- An unchecked photo is never shown as accepted. GPS data is stripped from photos. Phone numbers are masked in events.

## Tests
`.venv\Scripts\python -m pytest -q` (no Google access needed)

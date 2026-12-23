# Deploying the kanban board

**Status:** nothing here has been run yet. The `Dockerfile` is written but the image has not been built, so do step 1 before anything else.

You don't need any of this to use the board on your own computer. Run `./start_kanban.sh` for that.

## Choose where to run it

The board lives in one SQLite file, and that decides which option fits.

| | Cloud Run | Small VM (Compute Engine) |
|---|---|---|
| Good for | A public demo link | Real daily use |
| Is the board kept? | **No.** It is lost when the instance stops or you redeploy | Yes, on the VM's disk |
| Address | Public `https://…run.app` | Private, through an SSH tunnel |
| Cost | Little or nothing when idle | The VM is billed while it is running |

Do not mount a Cloud Storage bucket at `/data` on Cloud Run to keep the board. It lacks the file locking SQLite needs and can corrupt the database. Keeping data on Cloud Run would mean moving the app to Postgres (Cloud SQL), which is not built.

## What you need

- Docker Desktop, running
- A Google Cloud project with billing turned on
- The [gcloud CLI](https://cloud.google.com/sdk/docs/install)
- Optional: an Anthropic API key. Without one, only set phrases work, because neither option runs a local model.

## 1. Build and try the image locally

From the project folder:

```bash
docker build -t kanban .

export KANBAN_APP_TOKEN="$(openssl rand -hex 32)"
echo "$KANBAN_APP_TOKEN"      # save this: it is the password for the board

docker run --rm -p 8080:8080 -v kanban-data:/data \
  -e KANBAN_APP_TOKEN kanban
```

Open http://localhost:8080 and enter the token. Check that:

- the board opens and `add this task: test deploy` works
- after Ctrl+C and the same `docker run` again, the card is still there
- `curl -i http://localhost:8080/tasks` answers `401`

The token matters. There is no login, and anyone who has the token can read, change and export every task.

## 2. Set up Google Cloud (once)

```bash
export PROJECT_ID=your-project-id
export REGION=asia-south1     # pick one near you

gcloud auth login
gcloud config set project "$PROJECT_ID"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com compute.googleapis.com
```

Then follow **3A** or **3B**.

## 3A. Cloud Run (demo)

Store the secrets. The second one is optional:

```bash
printf %s "$KANBAN_APP_TOKEN" | gcloud secrets create kanban-app-token --data-file=-

read -rs ANTHROPIC_API_KEY    # paste the key, press Enter; nothing is shown
printf %s "$ANTHROPIC_API_KEY" | gcloud secrets create anthropic-api-key --data-file=-
```

Let the service read them. Leave out `anthropic-api-key` if you skipped it:

```bash
NUM=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
for s in kanban-app-token anthropic-api-key; do
  gcloud secrets add-iam-policy-binding "$s" \
    --member="serviceAccount:$NUM-compute@developer.gserviceaccount.com" \
    --role=roles/secretmanager.secretAccessor
done
```

Deploy. Google builds the image from the `Dockerfile`:

```bash
gcloud run deploy kanban --source . --region "$REGION" \
  --allow-unauthenticated \
  --max-instances 1 --memory 1Gi --timeout 300 \
  --set-secrets KANBAN_APP_TOKEN=kanban-app-token:latest,ANTHROPIC_API_KEY=anthropic-api-key:latest
```

- Without a model, remove `,ANTHROPIC_API_KEY=anthropic-api-key:latest`.
- `--allow-unauthenticated` lets a browser reach the page. The app's own token still protects the data, so never deploy without it.
- Keep `--max-instances 1`. Each instance would otherwise have its own separate board.

The command prints the address. Check it:

```bash
URL=$(gcloud run services describe kanban --region "$REGION" --format='value(status.url)')
curl "$URL/health"                                                # "ok":true
curl -s -o /dev/null -w '%{http_code}\n' "$URL/tasks"             # 401
```

Before you redeploy, use Export in the board to download a copy. The Excel file can be imported again through the chat.

## 3B. Small VM (keeps your data)

Build the image and store it in Artifact Registry:

```bash
gcloud artifacts repositories create kanban --repository-format=docker --location="$REGION"
export IMAGE="$REGION-docker.pkg.dev/$PROJECT_ID/kanban/app:v1"
gcloud builds submit --tag "$IMAGE" .
```

Create the VM and let it pull the image:

```bash
NUM=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
gcloud artifacts repositories add-iam-policy-binding kanban --location="$REGION" \
  --member="serviceAccount:$NUM-compute@developer.gserviceaccount.com" \
  --role=roles/artifactregistry.reader

gcloud compute instances create kanban-vm --zone "$REGION-a" \
  --machine-type e2-small --image-family cos-stable --image-project cos-cloud \
  --scopes cloud-platform
```

Connect with `gcloud compute ssh kanban-vm --zone "$REGION-a"`, then run this on the VM, using your own region and project:

```bash
IMAGE=asia-south1-docker.pkg.dev/your-project-id/kanban/app:v1
docker-credential-gcr configure-docker --registries="${IMAGE%%/*}"

umask 077
nano kanban.env     # or vi; add the two lines shown below
docker run -d --name kanban --restart unless-stopped \
  -p 127.0.0.1:8080:8080 -v kanban-data:/data --env-file kanban.env "$IMAGE"
```

`kanban.env` contains the following. Leave out the second line if you have no key:

```
KANBAN_APP_TOKEN=the-token-from-step-1
ANTHROPIC_API_KEY=your-key
```

The board is not open to the internet. From your own computer, open a tunnel and leave it running:

```bash
gcloud compute ssh kanban-vm --zone "$REGION-a" -- -N -L 8080:localhost:8080
```

Then open http://localhost:8080. For a public address, put an HTTPS proxy such as Caddy in front with your own domain. Do not open port 8080 directly, because the token would travel unencrypted.

To update, build a `v2` image, then on the VM run `docker pull` on it, `docker rm -f kanban`, and the same `docker run` with the new image. The `kanban-data` volume keeps the board.

## 4. If something goes wrong

| What you see | Likely cause |
|---|---|
| `Set KANBAN_APP_TOKEN to use this app from another machine` | The token is not reaching the container. Check the secret or `kanban.env` |
| `Access token required` | Wrong or missing token. A stray space or newline in the secret also causes this |
| Cloud Run says the container failed to start | Read the logs (below). If memory ran out, raise `--memory` |
| Chat only understands set phrases | No API key is set, or the chat's Model menu is on Local only |
| The board is empty again on Cloud Run | Expected: its disk is temporary |

Logs: `gcloud run services logs read kanban --region "$REGION"`, or `docker logs kanban` on the VM.

## 5. Record the demo GIF

1. Start the board with sample tasks only. A recording shows everything on screen.
2. Press Cmd+Shift+5 on the Mac and record the browser window for 20 to 30 seconds. A good sequence: add a task by chat, paste a list and confirm it, finish a task, drag a card, say `undo`.
3. Convert it (`brew install ffmpeg` if needed):

```bash
mkdir -p docs
ffmpeg -i recording.mov -vf "fps=10,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse" docs/demo.gif
```

4. Add `![Demo](docs/demo.gif)` near the top of `README.md`.

## 6. Remove everything

These delete the deployment, and for the VM also its board. Export first if you want to keep it.

```bash
# Cloud Run
gcloud run services delete kanban --region "$REGION"
gcloud secrets delete kanban-app-token
gcloud secrets delete anthropic-api-key

# VM
gcloud compute instances delete kanban-vm --zone "$REGION-a"
gcloud artifacts repositories delete kanban --location "$REGION"
```

Cloud Run also keeps built images in a repository called `cloud-run-source-deploy`. Delete that too if nothing else uses it.

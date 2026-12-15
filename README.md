# Room Availability Board

A small internal tool for finding and booking shared meeting rooms. The board shows ten rooms, their capacity and equipment, date-based availability, and a month calendar that labels booked rooms. Users can create an account, book a room for a full date, and cancel their own bookings. MongoDB stores accounts, rooms, bookings, and in-app booking notifications so data survives app restarts.

## Four DevOps tools

1. **GitHub** stores the source code and triggers the workflow.
2. **GitHub Actions** runs tests and builds the app image on pushes and pull requests targeting `main`.
3. **Docker** packages the Python app into a repeatable image.
4. **Kubernetes** runs the app and MongoDB, provides health checks, and keeps MongoDB data on a persistent volume.

MongoDB is the app's database, not an additional pipeline tool.

## Run it on this laptop

If the project is already on this laptop, no download or separate MongoDB server is needed:

1. Turn on the laptop and open **Docker Desktop**. Wait until Docker reports that it is running.
2. Open PowerShell in the project folder: `E:\OneDrive\Documents\ChatGPT\DevOps ABA`.
3. Start the app and database:

   ```powershell
   docker compose up
   ```

4. Open <http://localhost:8000> and sign in or create an account.

On a first run, use `docker compose up --build` to build the app image. To stop the app, press **Ctrl+C** in PowerShell. Accounts, rooms, bookings, and notifications remain in Docker's `mongo_data` volume across laptop restarts. `docker compose down` stops and removes the containers while keeping that data.

## Run locally

Install Docker and Docker Compose, then run:

```bash
docker compose up --build
```

Open <http://localhost:8000>. API docs are at <http://localhost:8000/docs>. The first startup seeds ten sample rooms. Create an account or sign in, then book a room for a date. The calendar shows the room name on each booked date. Users can cancel their own bookings and see updates from other users in the notification menu. The light/dark theme choice is saved in the browser. MongoDB data is retained in the `mongo_data` volume.

Authentication uses salted scrypt password hashes and signed, HTTP-only session cookies. Copy `.env.example` to `.env` and set a unique `SESSION_SECRET` before using real accounts. For an HTTPS deployment, set `SESSION_COOKIE_SECURE=true` and provide the secret through the deployment platform's secret store.

The root-level `accounts.txt` contains five demo-only username/password pairs. They are not created automatically: choose **Create an account** in the app and register each pair once before signing in. Do not reuse these sample passwords for real accounts.

To stop the app while keeping data, run `docker compose down`. To reset the sample database too, run `docker compose down -v`.

## Pipeline

GitHub Actions runs the workflow in `.github/workflows/ci.yml`. It installs the Python dependencies, runs unit tests, and builds a Docker image for each push or pull request targeting `main`. Kubernetes deployment remains a separate step: apply the manifests from `k8s/` to a configured cluster, then connect image publishing and deployment when the target cluster and registry are chosen.

### Run on local Kubernetes (Docker Desktop)

1. Start Docker Desktop and enable Kubernetes in **Settings → Kubernetes → Enable Kubernetes**. Wait until Docker Desktop reports that the cluster is running.
2. From this project folder, build the app image locally:

   ```bash
   docker build -t room-board:1.2.0 .
   ```

3. Apply MongoDB first, then the app:

   ```bash
   kubectl config use-context docker-desktop
   kubectl apply -f k8s/mongodb.yaml
   kubectl rollout status deployment/mongodb --timeout=180s
   kubectl apply -f k8s/room-board.yaml
   kubectl rollout status deployment/room-board --timeout=180s
   ```

4. Forward the service to your computer and open `http://localhost:8000`:

   ```bash
   kubectl port-forward service/room-board 8000:80
   ```

The MongoDB Deployment stores data in a PersistentVolumeClaim. To remove the Kubernetes app and database, run `kubectl delete -f k8s/room-board.yaml` and `kubectl delete -f k8s/mongodb.yaml`. Deleting the MongoDB manifest also deletes its claim and database data.

GitHub Actions currently tests and builds the image on its temporary hosted runner but does not publish it or deploy it. Local Kubernetes uses the image built on your machine above. Publishing and automatically deploying from GitHub Actions would require a container registry and cluster credentials, so those steps are not configured yet.

## Basic design

- Room documents contain a name, seat capacity, and equipment list.
- Booking documents contain the room ID, meeting title, booker's name, and a calendar date. Rooms are booked for the full day.
- The API rejects duplicate room/date bookings with HTTP 409 and past dates with HTTP 422.
- `/health` checks MongoDB connectivity for Kubernetes probes.
- MongoDB uses a PersistentVolumeClaim in Kubernetes and a named volume in Docker Compose.

## Run tests

```bash
python -m venv .venv
# Activate the environment, then:
pip install -r requirements-dev.txt
pytest -q
```

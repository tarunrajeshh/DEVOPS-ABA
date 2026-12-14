# Room Availability Board

A small internal tool for finding and booking shared meeting rooms. The board shows each room's capacity, equipment, and upcoming bookings. Users can create a booking or cancel one. MongoDB stores the rooms and bookings so the schedule survives app restarts.

## Four DevOps tools

1. **GitHub** stores the source code and triggers the workflow.
2. **GitHub Actions** runs tests and builds the app image on pushes and pull requests targeting `main`.
3. **Docker** packages the Python app into a repeatable image.
4. **Kubernetes** runs the app and MongoDB, provides health checks, and keeps MongoDB data on a persistent volume.

MongoDB is the app's database, not an additional pipeline tool.

## Run locally

Install Docker and Docker Compose, then run:

```bash
docker compose up --build
```

Open <http://localhost:8000>. API docs are at <http://localhost:8000/docs>. The first startup seeds three sample rooms: Cedar, Maple, and Oak. Bookings can be added and cancelled from the page. MongoDB data is retained in the `mongo_data` volume.

To stop the app while keeping data, run `docker compose down`. To reset the sample database too, run `docker compose down -v`.

## Pipeline

GitHub Actions runs the workflow in `.github/workflows/ci.yml`. It installs the Python dependencies, runs unit tests, and builds a Docker image for each push or pull request targeting `main`. Kubernetes deployment remains a separate step: apply the manifests from `k8s/` to a configured cluster, then connect image publishing and deployment when the target cluster and registry are chosen.

### Run on local Kubernetes (Docker Desktop)

1. Start Docker Desktop and enable Kubernetes in **Settings → Kubernetes → Enable Kubernetes**. Wait until Docker Desktop reports that the cluster is running.
2. From this project folder, build the app image locally:

   ```bash
   docker build -t room-board:latest .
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
- Booking documents contain the room ID, meeting title, booker's name, and timezone-aware start/end times.
- The API rejects overlapping bookings with HTTP 409 and invalid time ranges with HTTP 422.
- `/health` checks MongoDB connectivity for Kubernetes probes.
- MongoDB uses a PersistentVolumeClaim in Kubernetes and a named volume in Docker Compose.

## Run tests

```bash
python -m venv .venv
# Activate the environment, then:
pip install -r requirements-dev.txt
pytest -q
```

# Fieldwork Automotive CRM

A dealership CRM built with React, FastAPI and MongoDB. The first implementation covers vehicle enquiry capture, qualification and test-drive scheduling for Horizon Motors’ Indiranagar branch.

- [Requirements document](docs/Automotive-CRM-Requirements.docx)
- [Interactive UX reference](docs/automotive-ux-prototype.html)

## Run locally

Use Node 22.12+, Python 3.12+, uv and Docker Compose, or provide a local MongoDB instance.

```sh
docker compose up -d mongo
```

Start the API and web app in separate terminals.

```sh
cd backend
uv sync --locked
uv run uvicorn app.main:app --host 127.0.0.1 --reload
```

```sh
cd frontend
npm ci
npm run dev
```

Open http://127.0.0.1:5173. FastAPI serves OpenAPI documentation at http://127.0.0.1:8000/docs. The Vite proxy forwards API requests to the backend. Set `API_ORIGIN` for a different API address. The API accepts `MONGO_URI` and `MONGO_DATABASE` overrides.

## First slice

Create an enquiry, open its record and change its status. Qualification and loss require a note. The dashboard reads counts from MongoDB. On Test drives, choose an enquiry, advisor and half-hour slot in IST. The API derives the demonstrator from the requested model. MongoDB prevents duplicate active reservations for the advisor or demonstrator. Cancelling an appointment frees the slot and retains its history.

The local development workspace has one fixed organization and branch with demo advisors and models. Run on loopback and use fictional data. Authentication, user permissions, customer matching, lead conversion, booking and inventory are future milestones. The enquiry worklist filters its most recent 50 records. Production rollout also needs the operational checks and integrations in the requirements document.

## Verify

```sh
cd backend
MONGO_TEST_URI=mongodb://127.0.0.1:27017 uv run python -m pytest
```

The integration test creates and drops a unique temporary database on the selected local MongoDB instance.

```sh
cd frontend
npm run build
```

# Developing without Airflow: the Celery task executor

The `CELERY` task executor runs the same staging and process logic as the [local executor](local_executor.md), but
in a Celery worker instead of the backend process, and runs recurring re-ingestion with Celery beat. Use it to test
recurrence without the Airflow stack.

## Enabling it

```bash
make up-celery                              # Redis, celery-worker and celery-beat (`celery` Compose profile)
make run-backend-with-celery-task-executor  # backend with TASK_EXECUTOR=CELERY
cd apps/frontend && npm install && npm start
```

The worker and beat are built from the backend image and read `apps/backend/datafeeder.env`. They use host
networking, so they reach the data database and the host-run backend at `localhost`. The broker and result backend
are set by `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` (default: `redis://localhost:6379/0`).

## Recurrence

Celery beat runs `dispatch_scheduled_runs` every minute. It starts a "refresh from source" process run for each
dataset whose cron schedule matches that minute, with the same run id as the Airflow ingestion DAGs
(`<integrity_link_id>_<ts_nodash>`).

## Limitations

- **No task logs.** Logs stay in the worker output: `get_task_logs` returns an empty string.
- **No run history.** The events page reads the Airflow API, so the frontend hides it.
- **No timeout, no failure reason.** `get_task_note` always returns `None`: the wizard shows its generic message for every failed import, also when the Airflow and local executors name the reason (a JSON source that is not tabular or not UTF-8).
- The dispatch tick shares the default queue with staging/processing tasks: if all workers are busy for more than 50 s, that minute's scheduled runs are skipped.
- No overlap protection: a scheduled run can start while the previous one is still running, and the second one then fails.
- Deleting or reassigning a dataset does not cancel its Celery runs that are still running.
- Scheduled runs cannot be stopped.
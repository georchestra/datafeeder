"""Celery app of the CELERY task executor: worker tasks and beat schedule.

Worker:  celery -A src.services.executors.celery_app worker
Beat:    celery -A src.services.executors.celery_app beat

The staging/process tasks run the LOCAL executor's logic in the worker. Beat
triggers dispatch_scheduled_runs every minute, which starts the process runs of the
datasets whose recurrence schedule is due, as the ingestion DAGs of
apps/elt/dags/process-dag-generator.py do with Airflow.
"""

from collections.abc import Callable
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, cast

from celery import Celery
from celery.schedules import crontab
from data_manipulation.models import IntegrityTransformation, JoinTarget
from sqlmodel import Session, col, select

from src.core.callback import build_callback_url
from src.core.config import get_data_schema, get_settings
from src.core.db import datafeeder_engine
from src.core.logging import get_logger
from src.core.run_ids import make_scheduled_process_run_id
from src.core.task_executor import ProcessSource, TaskStatus
from src.models.integrity_link import IntegrityLink
from src.services.executors.local_executor import LocalTaskExecutor
from src.services.join_target import get_join_target

logger = get_logger()

STAGING_DAG_ID = "staging_dag"
PROCESS_DAG_ID = "process_dag"
STAGING_TASK = "datafeeder.staging"
PROCESS_TASK = "datafeeder.process"
DISPATCH_TASK = "datafeeder.dispatch_scheduled_runs"

_settings = get_settings()

celery_app = Celery(
    "datafeeder",
    broker=_settings.CELERY_BROKER_URL,
    backend=_settings.CELERY_RESULT_BACKEND,
)
celery_app.conf.update(  # pyright: ignore[reportUnknownMemberType]
    timezone="UTC",
    # Reports STARTED, mapped to TaskStatus.RUNNING
    task_track_started=True,
    beat_schedule={
        "dispatch-scheduled-runs": {
            "task": DISPATCH_TASK,
            "schedule": crontab(),
            # A late tick would compare the schedules to the wrong minute
            "options": {"expires": 50},
        }
    },
)


def _celery_task_id(dag_id: str, run_id: str) -> str:
    """Celery task id of a run: run ids are only unique per DAG."""
    return f"{dag_id}:{run_id}"


def send_run(task_name: str, dag_id: str, run_id: str, kwargs: dict[str, Any]) -> None:
    """Queue the run *run_id* of *dag_id* to the worker task *task_name*."""
    celery_app.send_task(  # pyright: ignore[reportUnknownMemberType]
        task_name, kwargs=kwargs, task_id=_celery_task_id(dag_id, run_id)
    )


def run_state(dag_id: str, run_id: str) -> str:
    """Celery state of the run *run_id* of *dag_id*: PENDING when unknown."""
    result = cast(Any, celery_app.AsyncResult(_celery_task_id(dag_id, run_id)))  # pyright: ignore[reportUnknownMemberType]
    return str(result.state)


def _task[F: Callable[..., None]](name: str) -> Callable[[F], F]:
    """celery_app.task, typed. Queue the task by name, with send_run."""
    return cast(Callable[[F], F], celery_app.task(name=name))  # pyright: ignore[reportUnknownMemberType]


class TaskRunFailedError(Exception):
    """Marks the Celery task as failed once the failure callback is called."""


class _WorkerRunner(LocalTaskExecutor):
    """The LOCAL executor's staging/process logic, run in the Celery worker."""

    def _call_callback_async(self, url: str | None, callback_type: str, reason: str = "") -> None:
        # The backend runs in another process: no self-connection to deadlock on
        self._call_callback(url, callback_type, reason)

    def raise_if_failed(self, dag_id: str, run_id: str) -> None:
        record = self._registry.pop((dag_id, run_id))
        if record.status == TaskStatus.FAILED:
            raise TaskRunFailedError(record.logs)


@lru_cache
def _runner() -> _WorkerRunner:
    return _WorkerRunner()


@_task(STAGING_TASK)
def run_staging(run_id: str, **kwargs: Any) -> None:
    runner = _runner()
    runner.trigger_staging_task(run_id=run_id, **kwargs)
    runner.raise_if_failed(STAGING_DAG_ID, run_id)


@_task(PROCESS_TASK)
def run_process(
    run_id: str,
    last_retrieval_timestamp: str | None = None,
    source: dict[str, Any] | None = None,
    join_target: dict[str, Any] | None = None,
    **kwargs: Any,
) -> None:
    runner = _runner()
    runner.trigger_process_task(
        run_id=run_id,
        last_retrieval_timestamp=(
            datetime.fromisoformat(last_retrieval_timestamp) if last_retrieval_timestamp else None
        ),
        source=ProcessSource(**source) if source else None,
        join_target=JoinTarget(**join_target) if join_target else None,
        **kwargs,
    )
    runner.raise_if_failed(PROCESS_DAG_ID, run_id)


def cron_matches(cron: str, moment: datetime) -> bool:
    """True when the 5-field cron expression *cron* fires at *moment*'s minute."""
    minute, hour, day_of_month, month_of_year, day_of_week = cron.split()
    schedule = crontab(
        minute=minute,
        hour=hour,
        day_of_week=day_of_week,
        day_of_month=day_of_month,
        month_of_year=month_of_year,
    )
    return (
        moment.minute in schedule.minute
        and moment.hour in schedule.hour
        and moment.day in schedule.day_of_month
        and moment.month in schedule.month_of_year
        # crontab counts days of the week from Sunday = 0
        and moment.isoweekday() % 7 in schedule.day_of_week
    )


def trigger_scheduled_run(link: IntegrityLink, logical_date: datetime, session: Session) -> None:
    """Re-ingest *link* from its source, as the ingestion DAG of process-dag-generator.py."""
    assert link.source_url and link.final_table_name
    integrity_link_id = str(link.id)
    run_id = make_scheduled_process_run_id(integrity_link_id, logical_date)
    transformation = link.integrity_transformation or {}
    join = IntegrityTransformation.model_validate(transformation).join
    join_target = get_join_target(join.integrity_link_id, session) if join else None
    callback_params = {
        "integrity_link_id": integrity_link_id,
        "final_table_name": link.final_table_name,
        "dag_id": PROCESS_DAG_ID,
        "dag_run_id": run_id,
    }
    source = ProcessSource(
        source=link.source_url,
        source_type=link.source_import_type.value.upper(),
        source_layer=link.source_layer,
        source_protocol=link.source_protocol,
        encrypted_credentials=link.source_password_encrypted,
    )
    send_run(
        PROCESS_TASK,
        PROCESS_DAG_ID,
        run_id,
        {
            "run_id": run_id,
            "final_table_name": link.final_table_name,
            "integrity_transformation": transformation,
            "success_callback_url": build_callback_url(
                "/internal/ingestion/process/dag_success", callback_params
            ),
            "failure_callback_url": build_callback_url(
                "/internal/ingestion/process/dag_failure", callback_params
            ),
            "target_schema": get_data_schema(link.integrity_organization.lower()),
            "source": source.model_dump(),
            "join_target": join_target.model_dump() if join_target else None,
        },
    )
    logger.info(f"Triggered scheduled process run {run_id}")


@_task(DISPATCH_TASK)
def dispatch_scheduled_runs() -> None:
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    with Session(datafeeder_engine) as session:
        links = session.exec(
            select(IntegrityLink).where(
                col(IntegrityLink.schedule).is_not(None), col(IntegrityLink.schedule) != ""
            )
        ).all()
        for link in links:
            assert link.schedule
            try:
                if cron_matches(link.schedule, now):
                    trigger_scheduled_run(link, now, session)
            except Exception:
                logger.exception(f"Failed to trigger the scheduled run of {link.id}")

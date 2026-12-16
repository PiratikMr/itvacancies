from utils import get_config
from config_ETL import DAGS_CONFIG_PATH, DEFAULT_ARGS
from airflow.decorators import dag
from airflow.operators.bash import BashOperator

backup = get_config(DAGS_CONFIG_PATH).get_config("Dags.BackupDB")


@dag(
    dag_id="Backup_database",
    default_args=DEFAULT_ARGS,
    tags=["bash", "postgresql", "backup"],
    schedule=backup.get_string("schedule") or None,
    max_active_runs=1,
    catchup=False
)
def create_dag():
    BashOperator(
        task_id="dump_database",
        bash_command='bash /opt/airflow/dags/scripts/dump_database.sh "$DUMP_DATE"',
        append_env=True,
        env={
            "DUMP_DATE": "{{ data_interval_end.in_timezone(dag.timezone) | ds }}",
            "BACKUP_REMOTE": backup.get_string("remote"),
            "KEEP_DUMPS": str(backup.get_int("keepDumps")),
            "RCLONE_CONF": backup.get_string("rcloneConf"),
        },
    )


create_dag()

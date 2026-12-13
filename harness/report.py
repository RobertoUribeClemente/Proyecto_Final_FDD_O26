"""Success rate and guess latency per scenario."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import polars as pl


@dataclass(frozen=True)
class Run:
    scenario: str
    passed: bool
    seconds: float
    latencies_ms: list[float] = field(default_factory=list)  # guess -> guess_result


def summarize(runs: list[Run]) -> pl.DataFrame:
    """One row per scenario, in running order, plus a `TOTAL` row."""
    rows = pl.DataFrame(
        {
            "escenario": [run.scenario for run in runs],
            "exito": [run.passed for run in runs],
            "segundos": [run.seconds for run in runs],
            "latencias": [run.latencies_ms for run in runs],
        },
        schema={
            "escenario": pl.String,
            "exito": pl.Boolean,
            "segundos": pl.Float64,
            "latencias": pl.List(pl.Float64),
        },
    )
    total = rows.with_columns(pl.lit("TOTAL").alias("escenario"))
    latency = pl.col("latencias").explode()
    return (
        pl.concat([rows, total])
        .group_by("escenario", maintain_order=True)
        .agg(
            pl.len().alias("corridas"),
            pl.col("exito").mean().alias("tasa_exito"),
            pl.col("segundos").mean().round(1).alias("segundos_promedio"),
            latency.count().alias("respuestas"),
            latency.mean().round(2).alias("latencia_promedio_ms"),
            latency.quantile(0.95, "nearest").round(2).alias("latencia_p95_ms"),
        )
    )


def publish(runs: list[Run], path: Path) -> None:
    """Print the table and save it as CSV."""
    table = summarize(runs)
    with pl.Config(tbl_rows=-1, tbl_cols=-1, tbl_width_chars=160, tbl_hide_dataframe_shape=True):
        print(table)
    path.parent.mkdir(parents=True, exist_ok=True)
    table.write_csv(path)

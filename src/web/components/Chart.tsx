"use client";

import { useState } from "react";

import type { ChartSeries, ChartSpec } from "../lib/types";

const PALETTE = [
  "var(--chart-1)",
  "var(--chart-2)",
  "var(--chart-3)",
  "var(--chart-4)",
  "var(--chart-5)",
  "var(--chart-6)",
];

interface NormalizedSeries {
  name: string;
  values?: number[];
  points?: [number, number][];
}

function finiteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function normalizeSeries(spec: ChartSpec): NormalizedSeries[] | null {
  if (!Array.isArray(spec.series) || spec.series.length === 0) return null;
  const normalized: NormalizedSeries[] = [];
  for (const raw of spec.series as ChartSeries[]) {
    if (!raw || typeof raw !== "object") return null;
    const name = typeof raw.name === "string" && raw.name ? raw.name : "Series";
    if (spec.chart_type === "scatter") {
      if (!Array.isArray(raw.points) || raw.points.length === 0) return null;
      const points: [number, number][] = [];
      for (const point of raw.points) {
        if (
          !Array.isArray(point) ||
          point.length !== 2 ||
          !finiteNumber(point[0]) ||
          !finiteNumber(point[1])
        ) {
          return null;
        }
        points.push([point[0], point[1]]);
      }
      normalized.push({ name, points });
    } else {
      if (!Array.isArray(raw.values) || raw.values.length === 0) return null;
      if (!raw.values.every(finiteNumber)) return null;
      const labels = Array.isArray(raw.labels)
        ? raw.labels
        : Array.isArray(spec.labels)
          ? spec.labels
          : null;
      if (labels && labels.length !== raw.values.length) return null;
      normalized.push({ name, values: [...raw.values] });
    }
  }
  return normalized;
}

function formatNumber(value: number): string {
  if (Math.abs(value) >= 1000) {
    return value.toLocaleString("en-US", { maximumFractionDigits: 1 });
  }
  return Number.isInteger(value) ? String(value) : value.toFixed(2);
}

function polar(cx: number, cy: number, radius: number, angle: number): [number, number] {
  return [cx + radius * Math.cos(angle), cy + radius * Math.sin(angle)];
}

function slicePath(
  cx: number,
  cy: number,
  outer: number,
  inner: number,
  start: number,
  end: number,
): string {
  const sweep = end - start;
  if (sweep >= Math.PI * 2 - 0.0001) {
    return [
      `M ${cx} ${cy - outer}`,
      `A ${outer} ${outer} 0 1 1 ${cx} ${cy + outer}`,
      `A ${outer} ${outer} 0 1 1 ${cx} ${cy - outer}`,
      inner > 0
        ? `M ${cx} ${cy - inner} A ${inner} ${inner} 0 1 0 ${cx} ${cy + inner} A ${inner} ${inner} 0 1 0 ${cx} ${cy - inner}`
        : "",
      "Z",
    ].join(" ");
  }
  const large = sweep > Math.PI ? 1 : 0;
  const [x1, y1] = polar(cx, cy, outer, start);
  const [x2, y2] = polar(cx, cy, outer, end);
  if (inner <= 0) {
    return `M ${cx} ${cy} L ${x1.toFixed(2)} ${y1.toFixed(2)} A ${outer} ${outer} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)} Z`;
  }
  const [x3, y3] = polar(cx, cy, inner, end);
  const [x4, y4] = polar(cx, cy, inner, start);
  return [
    `M ${x1.toFixed(2)} ${y1.toFixed(2)}`,
    `A ${outer} ${outer} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`,
    `L ${x3.toFixed(2)} ${y3.toFixed(2)}`,
    `A ${inner} ${inner} 0 ${large} 0 ${x4.toFixed(2)} ${y4.toFixed(2)}`,
    "Z",
  ].join(" ");
}

function DataTable({
  columns,
  rows,
  title,
}: {
  columns: string[];
  rows: (string | number | boolean | null)[][];
  title: string;
}) {
  return (
    <div className="table-wrap">
      <table aria-label={`${title || "Chart"} data table`} className="data-table">
        <thead>
          <tr>
            {columns.map((column, index) => (
              <th key={`${column}-${index}`} scope="col">
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, rowIndex) => (
            <tr key={`row-${rowIndex}`}>
              {row.map((cell, cellIndex) => (
                <td key={`cell-${rowIndex}-${cellIndex}`}>
                  {cell === null ? "—" : typeof cell === "boolean" ? (cell ? "true" : "false") : String(cell)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Chart({ spec }: { spec: ChartSpec }) {
  const [showTable, setShowTable] = useState(false);

  if (!spec || typeof spec !== "object") {
    return (
      <div className="artifact-error" role="alert">
        Chart data is unavailable.
      </div>
    );
  }

  const title = typeof spec.title === "string" ? spec.title : "Chart";

  if (spec.chart_type === "table") {
    const columns = Array.isArray(spec.columns) ? spec.columns : [];
    const rows = Array.isArray(spec.rows) ? spec.rows : [];
    if (columns.length === 0 || rows.some((row) => !Array.isArray(row) || row.length !== columns.length)) {
      return (
        <div className="artifact-error" role="alert">
          Table data is unavailable.
        </div>
      );
    }
    return <DataTable columns={columns} rows={rows} title={title} />;
  }

  const series = normalizeSeries(spec);
  if (!series) {
    return (
      <div className="artifact-error" role="alert">
        Chart data is unavailable.
      </div>
    );
  }

  const isScatter = spec.chart_type === "scatter";
  const isPie = spec.chart_type === "pie" || spec.chart_type === "donut";
  const width = 640;
  const height = 320;
  const margin = { top: 30, right: 24, bottom: 52, left: 58 };
  const plotWidth = width - margin.left - margin.right;
  const plotHeight = height - margin.top - margin.bottom;
  const baseLabels =
    !isScatter && !isPie && series[0]?.values
      ? (Array.isArray(series[0].values) ? spec.labels ?? null : null) ?? null
      : null;

  const allValues: number[] = [];
  if (isScatter) {
    for (const item of series) {
      for (const point of item.points ?? []) allValues.push(point[1]);
    }
  } else if (isPie) {
    for (const value of series[0]?.values ?? []) allValues.push(value);
  } else {
    for (const item of series) for (const value of item.values ?? []) allValues.push(value);
  }
  if (allValues.length === 0) {
    return (
      <div className="artifact-error" role="alert">
        Chart data is unavailable.
      </div>
    );
  }

  function buildTableFallback(): { columns: string[]; rows: (string | number | boolean | null)[][] } | null {
    const chartSeries: NormalizedSeries[] = series ?? [];
    if (isScatter) {
      const rows: (string | number | boolean | null)[][] = [];
      for (const item of chartSeries) {
        for (const point of item.points ?? []) rows.push([item.name, point[0], point[1]]);
      }
      return { columns: ["Series", "X", "Y"], rows };
    }
    if (isPie) {
      const labels = Array.isArray(spec.labels) ? spec.labels : [];
      const values = chartSeries[0]?.values ?? [];
      if (labels.length !== values.length) return null;
      return {
        columns: ["Label", chartSeries[0]?.name || "Value"],
        rows: labels.map((label, index) => [label, values[index]]),
      };
    }
    if (baseLabels && chartSeries.every((item) => item.values && item.values.length === baseLabels.length)) {
      return {
        columns: ["Label", ...chartSeries.map((item) => item.name)],
        rows: baseLabels.map((label, index) => [
          label,
          ...chartSeries.map((item) => (item.values ? item.values[index] : null)),
        ]),
      };
    }
    return null;
  }

  const tableFallback = buildTableFallback();
  if (showTable) {
    return (
      <div className="chart-figure">
        <div className="chart-toolbar">
          <span className="chart-title">{title}</span>
          <button
            aria-pressed={showTable}
            className="mini-button"
            onClick={() => setShowTable(false)}
            type="button"
          >
            Show chart
          </button>
        </div>
        {tableFallback ? (
          <DataTable columns={tableFallback.columns} rows={tableFallback.rows} title={title} />
        ) : (
          <div className="artifact-error" role="alert">
            Table fallback is unavailable for this chart.
          </div>
        )}
      </div>
    );
  }

  if (isPie) {
    const labels = Array.isArray(spec.labels) ? spec.labels : [];
    const values = series[0]?.values ?? [];
    if (labels.length !== values.length || values.some((value) => value < 0)) {
      return (
        <div className="artifact-error" role="alert">
          Chart data is unavailable.
        </div>
      );
    }
    const total = values.reduce((sum, value) => sum + value, 0);
    if (total <= 0) {
      return (
        <div className="artifact-error" role="alert">
          Chart data is unavailable.
        </div>
      );
    }
    const cx = 200;
    const cy = 160;
    const outer = 112;
    const inner = spec.chart_type === "donut" ? 62 : 0;
    let cursor = -Math.PI / 2;
    const slices = values.map((value, index) => {
      const start = cursor;
      const end = cursor + (value / total) * Math.PI * 2;
      cursor = end;
      return (
        <path
          d={slicePath(cx, cy, outer, inner, start, end)}
          fill={PALETTE[index % PALETTE.length]}
          key={`slice-${index}`}
        />
      );
    });
    return (
      <figure className={`chart-figure chart-theme-${typeof spec.theme?.name === "string" ? spec.theme.name : "default"}`}>
        <div className="chart-toolbar">
          <span className="chart-title">{title}</span>
          <button
            aria-pressed={showTable}
            className="mini-button"
            onClick={() => setShowTable(true)}
            type="button"
          >
            Show table
          </button>
        </div>
        <svg aria-label={title} className="chart-svg" role="img" viewBox="0 0 640 320">
          <title>{title}</title>
          <g>{slices}</g>
        </svg>
        <ul className="chart-legend">
          {labels.map((label, index) => (
            <li key={`${label}-${index}`}>
              <span
                aria-hidden="true"
                className="legend-swatch"
                style={{ background: PALETTE[index % PALETTE.length] }}
              />
              {label}: {formatNumber(values[index])}
            </li>
          ))}
        </ul>
        {Array.isArray(spec.annotations) && spec.annotations.length > 0 ? (
          <ul className="chart-annotations">
            {spec.annotations.map((annotation, index) => (
              <li key={`annotation-${index}`}>{annotation.label}</li>
            ))}
          </ul>
        ) : null}
      </figure>
    );
  }

  let xMin = 0;
  let xMax = 1;
  let yMin = Math.min(...allValues);
  let yMax = Math.max(...allValues);
  if (spec.chart_type === "bar" || spec.chart_type === "area") {
    yMin = Math.min(0, yMin);
    yMax = Math.max(0, yMax);
  }
  if (yMin === yMax) {
    yMin -= 1;
    yMax += 1;
  }
  if (isScatter) {
    const xs = series.flatMap((item) => (item.points ?? []).map((point) => point[0]));
    xMin = Math.min(...xs);
    xMax = Math.max(...xs);
    if (xMin === xMax) {
      xMin -= 1;
      xMax += 1;
    }
  }
  const yRange = yMax - yMin;
  const yScale = (value: number) => margin.top + plotHeight - ((value - yMin) / yRange) * plotHeight;
  const zeroY = yScale(Math.min(Math.max(0, yMin), yMax));

  const gridTicks = [0, 0.25, 0.5, 0.75, 1].map((ratio) => yMin + yRange * ratio);
  const maxSeriesPoints = Math.max(...series.map((item) => item.values?.length ?? 0));
  const primaryLabels =
    spec.labels && Array.isArray(spec.labels) && spec.labels.length === maxSeriesPoints
      ? spec.labels
      : null;
  const labelStep = maxSeriesPoints > 12 ? Math.ceil(maxSeriesPoints / 12) : 1;

  const xForIndex = (index: number, count: number) =>
    margin.left + (count <= 1 ? plotWidth / 2 : (index / (count - 1)) * plotWidth);

  const legendNames = series.map((item) => item.name);

  return (
    <figure className={`chart-figure chart-theme-${typeof spec.theme?.name === "string" ? spec.theme.name : "default"}`}>
      <div className="chart-toolbar">
        <span className="chart-title">{title}</span>
        <button
          aria-pressed={showTable}
          className="mini-button"
          onClick={() => setShowTable(true)}
          type="button"
        >
          Show table
        </button>
      </div>
      <svg aria-label={title} className="chart-svg" role="img" viewBox={`0 0 ${width} ${height}`}>
        <title>{title}</title>
        {gridTicks.map((tick, index) => {
          const y = yScale(tick);
          return (
            <g key={`grid-${index}`}>
              <line
                className="chart-grid"
                x1={margin.left}
                x2={width - margin.right}
                y1={y}
                y2={y}
              />
              <text className="chart-tick" textAnchor="end" x={margin.left - 8} y={y + 4}>
                {formatNumber(tick)}
              </text>
            </g>
          );
        })}
        <line
          className="chart-axis"
          x1={margin.left}
          x2={margin.left}
          y1={margin.top}
          y2={margin.top + plotHeight}
        />
        <line
          className="chart-axis"
          x1={margin.left}
          x2={width - margin.right}
          y1={margin.top + plotHeight}
          y2={margin.top + plotHeight}
        />
        {spec.y_axis_label ? (
          <text
            className="chart-axis-label"
            textAnchor="middle"
            transform={`rotate(-90 16 ${margin.top + plotHeight / 2})`}
            x={16}
            y={margin.top + plotHeight / 2}
          >
            {spec.y_axis_label}
          </text>
        ) : null}
        {spec.x_axis_label ? (
          <text
            className="chart-axis-label"
            textAnchor="middle"
            x={margin.left + plotWidth / 2}
            y={height - 10}
          >
            {spec.x_axis_label}
          </text>
        ) : null}

        {spec.chart_type === "bar"
          ? series.map((item, seriesIndex) => {
              const values = item.values ?? [];
              const groupWidth = plotWidth / Math.max(values.length, 1);
              const barWidth = Math.max(2, (groupWidth * 0.72) / series.length);
              return (
                <g key={`bars-${seriesIndex}`}>
                  {values.map((value, index) => {
                    const y = yScale(Math.max(value, 0));
                    const base = yScale(Math.min(value, 0));
                    const top = Math.min(y, base);
                    const barHeight = Math.max(1, Math.abs(base - y));
                    const x =
                      margin.left +
                      index * groupWidth +
                      (groupWidth - barWidth * series.length) / 2 +
                      seriesIndex * barWidth;
                    return (
                      <rect
                        fill={PALETTE[seriesIndex % PALETTE.length]}
                        height={barHeight}
                        key={`bar-${seriesIndex}-${index}`}
                        width={barWidth - 1}
                        x={x}
                        y={top}
                      />
                    );
                  })}
                </g>
              );
            })
          : null}

        {spec.chart_type === "line" || spec.chart_type === "area"
          ? series.map((item, seriesIndex) => {
              const values = item.values ?? [];
              const count = values.length;
              const coords = values.map((value, index) => {
                const x =
                  primaryLabels || count > 1
                    ? xForIndex(index, count)
                    : margin.left + plotWidth / 2;
                return [x, yScale(value)] as [number, number];
              });
              const points = coords.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(" ");
              const color = PALETTE[seriesIndex % PALETTE.length];
              return (
                <g key={`series-${seriesIndex}`}>
                  {spec.chart_type === "area" ? (
                    <polygon
                      fill={color}
                      opacity={0.22}
                      points={`${margin.left},${margin.top + plotHeight} ${points} ${margin.left + plotWidth},${margin.top + plotHeight}`}
                    />
                  ) : null}
                  <polyline fill="none" points={points} stroke={color} strokeWidth={2.5} />
                  {coords.map(([x, y], index) => (
                    <circle cx={x} cy={y} fill={color} key={`point-${index}`} r={2.6} />
                  ))}
                </g>
              );
            })
          : null}

        {spec.chart_type === "scatter"
          ? series.map((item, seriesIndex) => (
              <g key={`scatter-${seriesIndex}`}>
                {(item.points ?? []).map(([px, py], index) => {
                  const x = margin.left + ((px - xMin) / (xMax - xMin)) * plotWidth;
                  const y = yScale(py);
                  return (
                    <circle
                      cx={x}
                      cy={y}
                      fill={PALETTE[seriesIndex % PALETTE.length]}
                      key={`scatter-point-${seriesIndex}-${index}`}
                      r={4}
                    />
                  );
                })}
              </g>
            ))
          : null}

        {primaryLabels
          ? primaryLabels.map((label, index) =>
              index % labelStep === 0 ? (
                <text
                  className="chart-tick"
                  key={`xlabel-${index}`}
                  textAnchor="middle"
                  x={xForIndex(index, primaryLabels.length)}
                  y={margin.top + plotHeight + 20}
                >
                  {label.length > 12 ? `${label.slice(0, 11)}…` : label}
                </text>
              ) : null,
            )
          : null}
      </svg>
      {spec.legend !== false ? (
        <ul className="chart-legend">
          {legendNames.map((name, index) => (
            <li key={`${name}-${index}`}>
              <span
                aria-hidden="true"
                className="legend-swatch"
                style={{ background: PALETTE[index % PALETTE.length] }}
              />
              {name}
            </li>
          ))}
        </ul>
      ) : null}
      {Array.isArray(spec.annotations) && spec.annotations.length > 0 ? (
        <ul className="chart-annotations">
          {spec.annotations.map((annotation, index) => (
            <li key={`annotation-${index}`}>{annotation.label}</li>
          ))}
        </ul>
      ) : null}
      {spec.source ? <figcaption className="provenance-line">Source: {spec.source}</figcaption> : null}
    </figure>
  );
}

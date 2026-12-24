"use client";

import { BarChart, CustomChart, LineChart, ScatterChart } from "echarts/charts";
import {
  AxisPointerComponent,
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  TooltipComponent,
} from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { useEffect, useRef, useState } from "react";

import { tokens, type Tokens } from "@/lib/theme";

echarts.use([
  LineChart,
  BarChart,
  ScatterChart,
  CustomChart,
  GridComponent,
  TooltipComponent,
  AxisPointerComponent,
  MarkLineComponent,
  MarkAreaComponent,
  LegendComponent,
  DataZoomComponent,
  CanvasRenderer,
]);

export type EChartsOption = echarts.EChartsCoreOption;

/**
 * Thin ECharts wrapper: stable instance (no re-init on data), resize observer,
 * theme tokens read from CSS variables, no animation on data updates (charts stay
 * stable as data arrives; values are never tweened through unmeasured states).
 */
export function Chart({
  build,
  deps,
  height,
  ariaLabel,
  onClick,
  className,
}: {
  build: (t: Tokens) => EChartsOption;
  deps: unknown[];
  height: number | string;
  ariaLabel: string;
  onClick?: (params: { value?: unknown; seriesName?: string; dataIndex?: number; data?: unknown; componentType?: string }, chart: echarts.ECharts) => void;
  className?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  const [themeTick, setThemeTick] = useState(0);
  const clickRef = useRef(onClick);
  useEffect(() => {
    clickRef.current = onClick;
  }, [onClick]);

  useEffect(() => {
    if (!ref.current) return;
    const c = echarts.init(ref.current, undefined, { renderer: "canvas" });
    inst.current = c;
    const ro = new ResizeObserver(() => c.resize({ animation: { duration: 0 } }));
    ro.observe(ref.current);
    c.on("click", (p) => clickRef.current?.(p as never, c));
    c.getZr().on("click", (e) => {
      // clicks on empty plot area: report the x value of the first grid
      if (e.target) return;
      const pt = [e.offsetX, e.offsetY];
      if (!c.containPixel({ gridIndex: "all" }, pt)) return;
      const v = c.convertFromPixel({ gridIndex: 0 }, pt) as number[] | undefined;
      if (v) clickRef.current?.({ componentType: "grid", value: v[0] }, c);
    });
    const onTheme = () => setThemeTick((x) => x + 1);
    window.addEventListener("sentinel-theme", onTheme);
    return () => {
      window.removeEventListener("sentinel-theme", onTheme);
      ro.disconnect();
      c.dispose();
      inst.current = null;
    };
  }, []);

  useEffect(() => {
    const c = inst.current;
    if (!c) return;
    const t = tokens();
    const opt = build(t);
    c.setOption({ animation: false, textStyle: { fontFamily: "var(--font-geist-sans), sans-serif", color: t.text2 }, ...opt }, { notMerge: true, lazyUpdate: false });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, themeTick]);

  return <div ref={ref} role="img" aria-label={ariaLabel} className={className} style={{ height, width: "100%" }} />;
}

export function axisCommon(t: Tokens) {
  return {
    axisLine: { lineStyle: { color: t.border } },
    axisTick: { show: false },
    axisLabel: { color: t.text3, fontSize: 11, fontFamily: "var(--font-geist-mono), monospace" },
    splitLine: { lineStyle: { color: t.border, opacity: 0.55 } },
  };
}

export function tooltipCommon(t: Tokens) {
  return {
    backgroundColor: t.panel,
    borderColor: t.borderStrong,
    borderWidth: 1,
    textStyle: { color: t.text, fontSize: 12 },
    extraCssText: "box-shadow: var(--shadow-pop); border-radius: 8px; max-width: 320px; white-space: normal;",
    confine: true,
  };
}

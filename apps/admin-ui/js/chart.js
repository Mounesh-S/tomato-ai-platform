import { fmt, h, svg } from "./ui.js";

// Requests as bars (errors stacked in red) with p95 latency as a line on its own scale.
export function trafficChart(series) {
  const box = h("div", { class: "chart" });
  const tip = h("div", { class: "tip" });
  box.append(tip);
  const draw = () => {
    box.querySelector("svg")?.remove();
    const width = box.clientWidth, height = box.clientHeight;
    if (!width || !series.length) return;
    const pad = { left: 36, right: 44, top: 10, bottom: 24 };
    const plotWidth = width - pad.left - pad.right, plotHeight = height - pad.top - pad.bottom;
    const maxRequests = Math.max(1, ...series.map(point => point.requests));
    const maxLatency = Math.max(1, ...series.map(point => point.p95_ms ?? 0));
    const step = plotWidth / series.length;
    const barWidth = Math.max(2, step * 0.7);
    const yRequests = value => pad.top + plotHeight - (value / maxRequests) * plotHeight;
    const yLatency = value => pad.top + plotHeight - (value / maxLatency) * plotHeight;
    const hasLatency = index => series[index]?.p95_ms != null;
    const chart = svg("svg", { role: "img", "aria-label": "Requests and p95 latency over time" });
    for (const tick of [0, 0.5, 1]) {
      const y = pad.top + plotHeight - tick * plotHeight;
      chart.append(svg("line", { class: "grid-line", x1: pad.left, x2: width - pad.right, y1: y, y2: y }));
      chart.append(svg("text", { class: "axis", x: pad.left - 6, y: y + 4, "text-anchor": "end" }, fmt.compact(maxRequests * tick)));
      chart.append(svg("text", { class: "axis", x: width - pad.right + 6, y: y + 4 }, fmt.ms(maxLatency * tick)));
    }
    let line = "";
    series.forEach((point, index) => {
      const x = pad.left + index * step + (step - barWidth) / 2;
      const ok = point.requests - point.errors;
      chart.append(svg("rect", { x, y: yRequests(ok), width: barWidth, height: (ok / maxRequests) * plotHeight, rx: 2, fill: "color-mix(in srgb, var(--brand) 35%, transparent)" }));
      if (point.errors) chart.append(svg("rect", { x, y: yRequests(point.requests), width: barWidth, height: (point.errors / maxRequests) * plotHeight, rx: 2, fill: "var(--no)" }));
      if (hasLatency(index)) {
        const cx = pad.left + index * step + step / 2, cy = yLatency(point.p95_ms);
        // A quiet bucket breaks the line, so it never draws a slope across a time with no traffic.
        line += `${hasLatency(index - 1) ? "L" : "M"}${cx},${cy}`;
        // A point between two quiet buckets has no segment to draw, so it gets a dot.
        if (!hasLatency(index - 1) && !hasLatency(index + 1)) chart.append(svg("circle", { cx, cy, r: 3, fill: "var(--info)" }));
      }
    });
    if (line) chart.append(svg("path", { d: line, fill: "none", stroke: "var(--info)", "stroke-width": 2, "stroke-linejoin": "round" }));
    const labels = [0, Math.floor(series.length / 2), series.length - 1];
    for (const index of new Set(labels)) {
      chart.append(svg("text", { class: "axis", x: pad.left + index * step + step / 2, y: height - 6, "text-anchor": "middle" },
        new Date(series[index].at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })));
    }
    const guide = svg("line", { x1: 0, x2: 0, y1: pad.top, y2: pad.top + plotHeight, stroke: "var(--muted)", "stroke-dasharray": "3 3", opacity: 0 });
    chart.append(guide);
    chart.addEventListener("pointermove", event => {
      const index = Math.min(series.length - 1, Math.max(0, Math.floor((event.offsetX - pad.left) / step)));
      const point = series[index];
      const x = pad.left + index * step + step / 2;
      guide.setAttribute("x1", x); guide.setAttribute("x2", x); guide.setAttribute("opacity", 1);
      tip.textContent = `${fmt.time(point.at)} · ${fmt.count(point.requests)} requests · ${point.errors} errors · p95 ${fmt.ms(point.p95_ms)} · ${fmt.inr(point.spend_inr)}`;
      tip.style.setProperty("left", `${Math.min(Math.max(x, 140), width - 140)}px`);
      tip.style.setProperty("top", `${pad.top + 8}px`);
      tip.classList.add("show");
    });
    chart.addEventListener("pointerleave", () => { tip.classList.remove("show"); guide.setAttribute("opacity", 0) });
    box.prepend(chart);
  };
  const chartResizer = new ResizeObserver(draw);
  chartResizer.observe(box);
  return box;
}

"use strict";
// Everything shown comes from the JSON files the scheduled job writes. Text from outside sources is only ever
// inserted as text, never as HTML.

const $ = (s) => document.querySelector(s);
const SVG = "http://www.w3.org/2000/svg";
const add = (el, kids) => { for (const k of kids.flat(Infinity)) if (k !== null && k !== undefined && k !== false) el.append(k); return el; };
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "href") { if (/^https:\/\//.test(v)) { el.href = v; el.rel = "noopener"; el.target = "_blank"; } }
    else el.setAttribute(k, v === true ? "" : v);
  }
  return add(el, kids);
}
function s(tag, attrs, ...kids) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  return add(el, kids);
}
const pct = (x, d = 0) => (x === null || x === undefined ? "–" : (x * 100).toFixed(d) + "%");
const num = (x) => Number(x).toLocaleString("en-US");
const signed = (x, d = 1) => (Math.abs(x) < 0.05 && d === 1 ? "0.0" : (x > 0 ? "+" : "−") + Math.abs(x).toFixed(d));
const spread = (x) => (x === 0 ? "even" : (x > 0 ? "+" : "−") + Math.abs(x));
const plural = (n, w) => `${num(n)} ${w}${n === 1 ? "" : "s"}`;
const day = (d, o = { month: "short", day: "numeric" }) => new Date(d.slice(0, 10) + "T12:00:00").toLocaleDateString("en-US", o);
let teams = {}, theories = {};
const nick = (a) => (teams[a] ? teams[a].nick : a);

/* ---------- tooltip ---------- */
const tip = $("#tip");
function hover(el, text) {
  const show = (x, y) => {
    tip.textContent = text; tip.hidden = false;
    const r = tip.getBoundingClientRect();
    tip.style.left = Math.max(8, Math.min(x - r.width / 2, innerWidth - r.width - 8)) + "px";
    tip.style.top = (y - r.height - 14 < 8 ? y + 18 : y - r.height - 14) + "px";
  };
  el.addEventListener("pointermove", (e) => show(e.clientX, e.clientY));
  el.addEventListener("pointerdown", (e) => show(e.clientX, e.clientY));
  el.addEventListener("pointerleave", () => { tip.hidden = true; });
}
addEventListener("scroll", () => { tip.hidden = true; }, { passive: true });

/* ---------- tab 1: games ---------- */
const TAGS = { injury: "Injury", oldteam: "Old team", return: "Coming back", rest: "Tired legs", form: "Form", payback: "Payback", weather: "Weather", money: "Money" };

function evidence(key) {
  const t = theories[key];
  if (!t) return null;
  const say = {
    oldteam: () => `What history says: in ${num(t.n)} games against a former team, players scored ${signed(t.mean)} points compared with their usual. ` +
      (t.verdict === "yes" ? "The bump is real." : "On average there is no real bump, so weigh the person, not the rule."),
    back: () => `What history says: in ${num(t.n)} first games back, players scored ${signed(t.mean)} points compared with their usual and played ${signed(t.minutes)} minutes. ` +
      (t.verdict === "opposite" ? "Sitting out has meant less scoring, not a boost." : t.verdict === "yes" ? "There is a boost." : "No clear effect."),
    tired: () => `What history says: teams on a back-to-back against a rested opponent covered ${pct(t.rate, 1)} of ${num(t.n)} spreads. ` +
      (t.verdict === "yes" ? "Fading them has paid." : "The line already accounts for it."),
    weather: () => `What history says: games are indoors. On the ${num(t.n)} harshest weather days, overs hit ${pct(t.rate)}. ` +
      (t.verdict === "no" || t.verdict === "small" ? "No sign that weather changes the score." : "That is more than luck."),
    propstar: () => `What history says: points overs on lines of 24.5 and up hit ${pct(t.rate)} of ${num(t.n)} times. The prices implied ${pct(t.expect)}. ` +
      (t.verdict === "yes" ? "The number has been set too high." : "No clear lean."),
  }[key];
  return say ? h("p", { class: "evidence" }, say()) : null;
}

const section = (title, note, ...body) => h("details", {}, h("summary", {}, title, h("span", {}, note)), h("div", { class: "body" }, body));
const row = (main, sub, link) => h("li", {}, link ? h("a", { href: link }, main) : main, sub && h("span", { class: "sub" }, sub));

function injuryRow(p) {
  const bits = [p.status, p.what, p.pts !== null && `${p.old_avg ? "averaged" : "averages"} ${p.pts} pts${p.old_avg ? " last season" : ""}`,
    p.missed ? `missed ${plural(p.missed, "game")}` : p.status === "Out" && p.missed === 0 ? "played last game" : null,
    p.back && p.status === "Out" ? `expected back ${day(p.back, p.back.slice(0, 4) === String(new Date().getFullYear()) ? undefined : { month: "short", day: "numeric", year: "numeric" })}` : null];
  return row(p.name, bits.filter(Boolean).join(" · "), p.url);
}

function gameCard(g) {
  const start = new Date(g.start), b = g.betting, sides = [g.away, g.home];
  const time = start.toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZoneName: "short" });
  const lines = !b ? h("p", { class: "lines muted" }, "Betting lines are not posted yet.") : h("div", { class: "lines" },
    h("span", {}, `${nick(g.home)} `, h("b", {}, spread(b.spread))),
    b.total !== null && h("span", {}, "Total ", h("b", {}, b.total)),
    b.money !== null && h("span", {}, h("b", {}, b.money + "%"), ` of money on the ${nick(b.team)}`));
  const know = g.top.length ? h("ul", { class: "know" }, g.top.map((t) => h("li", {}, h("span", { class: "tag" }, TAGS[t.kind] || t.kind), h("span", {}, t.text))))
    : h("p", { class: "muted", style: "margin-top:12px" }, "Nothing unusual stands out for this one.");

  const main = g.out.filter((p) => p.role !== "depth"), deep = g.out.filter((p) => p.role === "depth");
  const injuries = section("Injuries", main.length ? plural(main.length, "regular") : "No regulars",
    h("div", { class: "two" }, sides.map((t) => {
      const a = main.filter((p) => p.team === t), d = deep.filter((p) => p.team === t);
      return h("div", {}, h("h3", {}, nick(t)), a.length ? h("ul", { class: "rows" }, a.map(injuryRow)) : h("p", { class: "muted small" }, "No regulars listed."),
        d.length > 0 && h("p", { class: "muted small", style: "margin-top:6px" }, "Bench: " + d.map((p) => p.name).join(", ")));
    })));

  const old = section("Facing an old team", g.old_team.length ? plural(g.old_team.length, "player") : "None",
    g.old_team.length > 0 && h("ul", { class: "rows" }, g.old_team.map((p) => row(`${p.name} (${nick(p.team)})`,
      [`with the ${nick(p.opp)} ${p.years}`, p.first_back ? "first game against them since" : p.n ? `${p.avg_vs} pts in ${plural(p.n, "game")} against them, usual ${p.usual ?? "–"}` : null,
        p.prop && `points line ${p.prop}`].filter(Boolean).join(" · ")))), evidence("oldteam"));

  const ret = section("Coming back from sitting out", g.returning.length ? plural(g.returning.length, "player") : "None",
    g.returning.length > 0 && h("ul", { class: "rows" }, g.returning.map((p) => row(`${p.name} (${nick(p.team)})`,
      [`missed the last ${p.missed === 1 ? "game" : p.missed + " games"}`, `averages ${p.pts} pts`, p.diff !== null && `${signed(p.diff)} pts in ${p.n} past first games back`,
        p.prop && `points line ${p.prop}`].filter(Boolean).join(" · ")))), evidence("back"));

  const st = (t) => {
    const x = g.state[t];
    return [x.rest === null ? "First game" : x.b2b ? "Played last night" : `${plural(x.rest, "day")} off`,
      x.miles > 0 && `${num(x.miles)} miles from last game (${x.from})`, x.tz_shift ? `${Math.abs(x.tz_shift)}-hour time change` : null,
      x.road_trip >= 3 && `game ${x.road_trip + (t === g.away || g.neutral ? 1 : 0)} of a road trip`, x.last4 >= 3 && `game ${x.last4} in 4 nights`].filter(Boolean).join(" · ");
  };
  const w = g.weather;
  const travel = section("Rest, travel and weather", sides.map((t) => `${nick(t)}: ${g.state[t].b2b ? "back-to-back" : g.state[t].rest === null ? "opener" : plural(g.state[t].rest, "day") + " off"}`).join(", "),
    h("ul", { class: "rows" }, sides.map((t) => row(nick(t), st(t))),
      w && row(`Outside in ${g.city}`, `${w.sky}, ${w.temp}°F, wind ${w.wind} mph${w.gust >= 40 ? ` with gusts to ${w.gust}` : ""}${w.snow ? `, ${w.snow} in. of snow in the past day` : ""}`),
      g.alt >= 4000 && row("Altitude", `${num(g.alt)} feet, which visiting teams feel late in games`)),
    evidence("tired"), evidence("weather"));

  const betting = b && section("The money", b.money !== null ? `${b.money}% ${nick(b.team)}` : "",
    h("ul", { class: "rows" },
      row("Spread", `${nick(g.home)} ${spread(b.spread)}` + (b.opened !== null ? `, opened ${spread(b.opened)}` : "")),
      b.total !== null && row("Total", `${b.total}` + (b.total_opened !== null ? `, opened ${b.total_opened}` : "")),
      b.money !== null && row("Spread bets", `${b.tickets}% of bets and ${b.money}% of money on the ${nick(b.team)}`),
      b.over_money !== null && row("Over or under", `${b.over_bets}% of bets and ${b.over_money}% of money on the over`)));
  const stars = g.stars.length > 0 && section("Star points lines", plural(g.stars.length, "player"),
    h("ul", { class: "rows" }, g.stars.map((p) => row(`${p.name} (${nick(p.team)})`, `line ${p.line} · averages ${p.avg}`))), evidence("propstar"));

  const lm = g.last_meeting;
  const more = section("More", "form, history, news",
    h("ul", { class: "rows" }, sides.map((t) => g.state[t].form && row(`${nick(t)} form`, `${g.state[t].form} in the last ${g.state[t].form.split("-").reduce((a, c) => a + +c, 0)}, ${g.state[t].streak > 0 ? "won" : "lost"} ${Math.abs(g.state[t].streak)} straight`)),
      lm && row("Last meeting", `${nick(lm.winner)} won ${lm.score} on ${day(lm.date, { month: "short", day: "numeric", year: "numeric" })}${lm.playoffs ? " in the playoffs" : ""}`),
      g.motive.map((p) => row(`${p.name} (${nick(p.team)})`, p.why.join(" · "))),
      g.refs.length > 0 && row("Referees", g.refs.map((r) => r.n >= 60 ? `${r.name} (overs ${pct(r.over)} in ${num(r.n)} games)` : r.name).join(", ")),
      g.news.map((n) => row(n.title, `${nick(n.team)} news from ESPN`, n.url))));

  return h("article", { class: "card" },
    h("div", { class: "match" },
      h("h2", { class: "teams" }, `${nick(g.away)} `, h("small", {}, g.away_rec || ""), g.neutral ? " vs. " : " at ", `${nick(g.home)} `, h("small", {}, g.home_rec || "")),
      h("p", { class: "when" }, g.live === "in" ? "In progress" : time, g.tv && ` · ${g.tv}`)),
    lines, know, injuries, old, ret, travel, betting, stars, more);
}

function renderGames(data) {
  const root = $("#games"), days = [...new Set(data.games.map((g) => g.date))];
  if (!days.length) { root.replaceChildren(h("p", { class: "empty" }, "No NBA games in the next week. This page fills in by itself when the schedule picks up.")); return; }
  const list = h("div", { "aria-live": "polite" }), bar = h("div", { class: "days", role: "group", "aria-label": "Choose a day" });
  const show = (d) => {
    for (const b of bar.children) b.setAttribute("aria-pressed", String(b.dataset.day === d));
    list.replaceChildren(...data.games.filter((g) => g.date === d).map(gameCard));
  };
  for (const d of days) {
    const n = data.games.filter((g) => g.date === d).length;
    bar.append(h("button", { type: "button", "data-day": d, onclick: () => show(d) }, `${day(d, { weekday: "short", month: "short", day: "numeric" })} (${n})`));
  }
  root.replaceChildren(bar, list);
  show(days[0]);
}

/* ---------- charts ---------- */
function chartTable(head, rows) {
  return h("details", { class: "tableview" }, h("summary", {}, "Show the numbers"),
    h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, head.map((c, i) => h("th", { class: i ? "n" : null }, c)))),
      h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c, i) => h("td", { class: i ? "n" : null }, c))))))));
}

// Redraws a chart at its real width, so labels keep their size on a phone.
function fit(draw) {
  const box = h("div"); let last = 0;
  new ResizeObserver(([e]) => { const w = Math.round(Math.min(860, e.contentRect.width)); if (w > 0 && Math.abs(w - last) > 4) { last = w; box.replaceChildren(draw(w)); } }).observe(box);
  return box;
}

// Dots with their 95% range, against a dashed reference line.
function dotChart({ title, note, rows, value, lo, hi, ref, refName, color, unit, axis }) {
  const chart = fit((W) => {
  const H = 280, L = 40, R = 4, T = 22, B = 48, y0 = 0.3, y1 = 0.7, tight = W < 480;
  const y = (v) => T + (H - T - B) * (1 - (Math.min(y1, Math.max(y0, v)) - y0) / (y1 - y0));
  const step = (W - L - R) / rows.length, x = (i) => L + step * (i + 0.5);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": title });
  for (const t of [0.3, 0.4, 0.5, 0.6, 0.7]) svg.append(s("line", { x1: L, x2: W - R, y1: y(t), y2: y(t), stroke: "var(--grid)" }), s("text", { x: L - 8, y: y(t) + 4, "text-anchor": "end" }, pct(t)));
  svg.append(s("line", { x1: L, x2: W - R, y1: y(ref), y2: y(ref), stroke: "var(--soft)", "stroke-width": 1.5, "stroke-dasharray": "6 4" }));
  rows.forEach((r, i) => {
    const v = value(r), text = `${r.label}: ${pct(v, 1)} ${unit}. ${num(r.n)} on record, likely range ${pct(lo(r))} to ${pct(hi(r))}. ${refName}: ${pct(ref)}.`;
    svg.append(s("line", { x1: x(i), x2: x(i), y1: y(lo(r)), y2: y(hi(r)), stroke: color, "stroke-width": 2, "stroke-linecap": "round", opacity: 0.55 }),
      s("circle", { cx: x(i), cy: y(v), r: 6, fill: color, stroke: "var(--card)", "stroke-width": 2 }),
      s("text", { x: x(i), y: Math.min(y(hi(r)), y(ref) - 2) - 7, "text-anchor": "middle", class: "val" }, pct(v)),
      s("text", { x: x(i), y: H - B + 18, "text-anchor": "middle" }, tight ? r.label.replace("Under ", "<").replace(" and up", "+").replace(" to ", "–") : r.label));
    const hit = s("rect", { x: x(i) - step / 2, y: T, width: step, height: H - T - B, class: "hit" });
    hover(hit, text); svg.append(hit);
  });
  svg.append(s("text", { x: L + (W - L - R) / 2, y: H - 8, "text-anchor": "middle" }, axis));
  return svg;
  });
  return h("figure", {}, h("figcaption", {}, title), note && h("p", { class: "small muted" }, note), chart,
    h("div", { class: "key" }, h("span", {}, h("i", { style: `background:${color}` }), "Result, with its likely range"), h("span", {}, h("i", { class: "dash" }), `${refName} (${pct(ref)})`)),
    chartTable([axis, "Result", "Likely range", "Sample"], rows.map((r) => [r.label, pct(value(r), 1), `${pct(lo(r))}–${pct(hi(r))}`, num(r.n)])));
}

function seasonChart(rows) {
  const chart = fit((W) => {
  const H = 250, L = 40, R = 76, T = 14, B = 34, y0 = 0.4, y1 = 0.6, every = W < 480 ? 5 : 3;
  const first = +rows[0].season.slice(0, 4), last = +rows[rows.length - 1].season.slice(0, 4);
  const x = (r) => L + (W - L - R) * (+r.season.slice(0, 4) - first) / (last - first), y = (v) => T + (H - T - B) * (1 - (Math.min(y1, Math.max(y0, v)) - y0) / (y1 - y0));
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": "Favorites covering and overs hitting by season" });
  for (const t of [0.4, 0.45, 0.5, 0.55, 0.6]) svg.append(s("line", { x1: L, x2: W - R, y1: y(t), y2: y(t), stroke: "var(--grid)" }), s("text", { x: L - 8, y: y(t) + 4, "text-anchor": "end" }, pct(t)));
  svg.append(s("line", { x1: L, x2: W - R, y1: y(0.5), y2: y(0.5), stroke: "var(--soft)", "stroke-width": 1.5, "stroke-dasharray": "6 4" }));
  const end = [];
  for (const [k, c, name] of [["fav", "var(--s1)", "Favorites"], ["over", "var(--s2)", "Overs"]]) {
    let d = "", prev = null;
    for (const r of rows) { const yr = +r.season.slice(0, 4); d += `${prev === yr - 1 ? "L" : "M"}${x(r).toFixed(1)} ${y(r[k].rate).toFixed(1)}`; prev = yr; }
    svg.append(s("path", { d, fill: "none", stroke: c, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    for (const r of rows) svg.append(s("circle", { cx: x(r), cy: y(r[k].rate), r: 4, fill: c, stroke: "var(--card)", "stroke-width": 1.5 }));
    end.push({ name, y: y(rows[rows.length - 1][k].rate) + 4 });
  }
  if (Math.abs(end[0].y - end[1].y) < 15) { const top = end[0].y < end[1].y ? 0 : 1, mid = (end[0].y + end[1].y) / 2; end[top].y = mid - 7.5; end[1 - top].y = mid + 7.5; }
  for (const e of end) svg.append(s("text", { x: W - R + 10, y: e.y, class: "val" }, e.name));
  rows.forEach((r, i) => {
    if ((i % every === 0 && i < rows.length - 2) || i === rows.length - 1) svg.append(s("text", { x: Math.max(24, x(r)), y: H - 10, "text-anchor": "middle" }, r.season));
    const gap = (W - L - R) / (last - first), hit = s("rect", { x: x(r) - gap / 2, y: T, width: gap, height: H - T - B, class: "hit" });
    hover(hit, `${r.season}: favorites covered ${pct(r.fav.rate, 1)}, overs hit ${pct(r.over.rate, 1)}, ${num(r.games)} games`); svg.append(hit);
  });
  return svg;
  });
  return h("figure", {}, chart, h("div", { class: "key" }, h("span", {}, h("i", { style: "background:var(--s1)" }), "Favorites covering"), h("span", {}, h("i", { style: "background:var(--s2)" }), "Overs hitting"), h("span", {}, h("i", { class: "dash" }), "Coin flip (50%)")),
    chartTable(["Season", "Favorites covered", "Overs hit", "Games"], rows.map((r) => [r.season, pct(r.fav.rate, 1), pct(r.over.rate, 1), num(r.games)])));
}

/* ---------- calculator ---------- */
function calculator(look) {
  const st = { kind: "fav", line: 6, total: 225, money: 80 };
  const out = h("div", { class: "answer", "aria-live": "polite" });
  const lineText = h("span"), moneyText = h("span");
  const lineIn = h("input", { type: "range", min: 1, max: 15, step: 0.5, value: st.line }), moneyIn = h("input", { type: "range", min: 50, max: 95, step: 5, value: st.money });
  const range = (k, n) => { // 95% likely range for a rate
    if (!n) return [0, 1];
    const z = 1.96, p = k / n, c = (p + z * z / (2 * n)) / (1 + z * z / n), w = z * Math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n);
    return [c - w, c + w];
  };
  function draw() {
    const over = st.kind === "over";
    lineText.textContent = over ? `Total around ${st.total} (within 5 points)` : `${st.kind === "fav" ? "Favored" : "Underdog"} by around ${st.line} (within 2 points)`;
    moneyText.textContent = `At least ${st.money}% of the money on ${over ? "the over" : "them"}`;
    let n, lost, kids;
    if (over) {
      const g = look.totals.filter((r) => Math.abs(r[0] - st.total) <= 5 && r[1] >= st.money && r[3] !== 0);
      n = g.length; lost = g.filter((r) => r[3] < 0).length;
      kids = [h("strong", {}, `The over lost ${pct(n ? lost / n : null)} of the time`)];
    } else {
      const g = look.sides.filter((r) => (st.kind === "fav" ? r[0] < 0 : r[0] > 0) && Math.abs(Math.abs(r[0]) - st.line) <= 2 && r[1] >= st.money);
      const bets = g.filter((r) => r[4] !== 0), odds = g.filter((r) => r[5] !== null);
      n = bets.length; lost = bets.filter((r) => r[4] < 0).length;
      const out1 = g.filter((r) => !r[3]).length / g.length, exp = 1 - odds.reduce((a, r) => a + r[5], 0) / odds.length;
      kids = [h("strong", {}, `They lost the bet ${pct(n ? lost / n : null)} of the time`),
        h("p", {}, `They lost the game outright ${pct(out1)} of the time. The odds expected ${pct(exp)}.`)];
    }
    if (n < 20) { out.replaceChildren(h("strong", {}, "Too few games to say"), h("p", { class: "muted" }, `Only ${plural(n, "game")} since ${day(look.from, { month: "long", year: "numeric" })} match. Lower the money share or change the line.`)); return; }
    const [a, b] = range(lost, n);
    out.replaceChildren(...kids, h("p", { class: "muted small" }, `${plural(n, "game")}. With a sample this size the true rate is likely between ${pct(a)} and ${pct(b)}, ` +
      (a > 0.5 ? "which is above a coin flip. Try nearby settings too: one hot spot among many is often luck." : b < 0.5 ? "which is below a coin flip. Try nearby settings too: one cold spot among many is often luck." : "so a plain coin flip fits.")));
  }
  const radio = (v, label) => h("label", {}, h("input", { type: "radio", name: "kind", value: v, checked: v === st.kind, onchange: () => {
    st.kind = v;
    const over = v === "over";
    Object.assign(lineIn, over ? { min: 205, max: 250, step: 1 } : { min: 1, max: 15, step: 0.5 });
    lineIn.value = over ? st.total : st.line; draw();
  } }), h("span", { class: "pill" }, label));
  lineIn.addEventListener("input", () => { st[st.kind === "over" ? "total" : "line"] = +lineIn.value; draw(); });
  moneyIn.addEventListener("input", () => { st.money = +moneyIn.value; draw(); });
  draw();
  return h("div", { class: "calc" }, h("fieldset", {}, h("legend", {}, "The crowd was on"), radio("fav", "A favorite"), radio("dog", "An underdog"), radio("over", "The over")),
    h("label", { class: "range" }, lineText, lineIn), h("label", { class: "range" }, moneyText, moneyIn), out);
}

/* ---------- tab 2: market ---------- */
const VERDICT = { yes: "Holds up", slight: "Slight lean", no: "No sign of it", opposite: "Opposite is true", small: "Too few games" };
function theoryResult(t) {
  if (t.kind === "mean") return `${signed(t.mean)} points and ${signed(t.minutes)} minutes compared with usual, over ${num(t.n)} games`;
  if (t.kind === "spread") return `Across ${t.refs} referees, the gaps between them are ${t.verdict === "no" ? "about what luck produces" : "bigger than luck produces"}`;
  const vs = Math.abs(t.expect - 0.5) > 0.002 ? `The odds implied ${pct(t.expect, 1)}` : "A coin flip is 50%";
  return `${pct(t.rate, 1)} ${t.what} in ${num(t.n)} cases. ${vs}`;
}
const block = (title, ...kids) => h("section", { class: "card block" }, h("h2", {}, title), kids);

function renderMarket(m, look) {
  const T = theories, top = m.buckets[m.buckets.length - 1], star = T.propstar, model = m.model, best = model.scores[model.best];
  const gameKeys = ["money90", "money80", "upset90", "reverse", "showcase", "overs"], hits = gameKeys.filter((k) => T[k] && T[k].verdict === "yes");
  const starHolds = star && star.verdict === "yes";
  const L = m.lopsided, oneSeason = L.season_n > L.all_n * 0.6, seasonName = (y) => `${y - 1}-${String(y).slice(2)}`;
  const headline = (hits.length ? "Some game bets do lean against the crowd." : "Game lines show no sign of being rigged against the crowd.") + (starHolds ? " Star player overs are a different story." : "");

  const hero = block(headline,
    h("div", { class: "hero" },
      h("div", { class: "stat" + (T.money90.verdict === "yes" ? " found" : "") }, h("div", { class: "big" }, pct(1 - top.rate)),
        h("p", {}, `How often a team lost the bet when 90% or more of the money was on it (${num(top.n - top.k)} of ${num(top.n)}). A coin flip is 50%.`),
        h("p", { class: "muted small" }, `Those teams lost the game outright ${pct(top.lost)} of the time. The odds expected ${pct(top.lost_expected)}.${oneSeason ? ` ${num(L.season_n)} of the ${num(L.all_n)} games are from ${seasonName(L.season)}.` : ""}`)),
      star && h("div", { class: "stat" + (starHolds ? " found" : "") }, h("div", { class: "big" }, pct(star.rate)),
        h("p", {}, `How often the over hit on star points lines of 24.5 and up, in ${num(star.n)} tries. The prices implied ${pct(star.expect)}.`),
        h("p", { class: "muted small" }, `Betting every one of those overs ${star.ret_over < 0 ? "lost" : "made"} about $${Math.abs(star.ret_over * 100).toFixed(0)} per $100. Taking every under ${Math.abs(star.ret_under) < 0.05 ? "came close to breaking even" : star.ret_under > 0 ? `made about $${(star.ret_under * 100).toFixed(0)}` : `lost about $${(-star.ret_under * 100).toFixed(0)}`}.`))),
    starHolds && h("p", {}, "The likely reason is price: fans love star overs, so books can set the number high and still get the bets. Either way, those overs have been a losing bet."),
    h("p", { class: "muted small" }, `Based on ${num(m.games)} games from ${day(m.from, { month: "long", year: "numeric" })} to ${day(m.to, { month: "long", day: "numeric", year: "numeric" })}.`));

  const calc = block("If this much money is on a team, how often do they lose?", calculator(look));
  const buckets = m.buckets.map((b) => ({ ...b, rate: 1 - b.rate, lo: 1 - b.hi, hi: 1 - b.lo }));
  const crowd = block("Does piling on more money make a team lose?",
    dotChart({ title: "How often the crowd's team lost the bet", rows: buckets, value: (r) => r.rate, lo: (r) => r.lo, hi: (r) => r.hi, ref: 0.5, refName: "Coin flip", color: "var(--s1)", unit: "lost the bet", axis: "Share of the spread money on that team" }),
    h("p", {}, `${oneSeason ? `Money was reported as far more one-sided in ${seasonName(L.season)}, so that season fills the last row. ` : ""}Taking the most one-sided tenth of games from every season instead, the crowd's team lost the bet ${pct(L.rate)} of ${num(L.n)} times.`),
    h("p", { class: "muted small" }, `If books were fixing even ${Math.ceil(m.detectable * 100)}% of games with 80% or more on one side, a sample of ${num(m.n80)} would very likely show it. A handful of fixed games would not show up here.`));
  const props = m.prop_buckets.length > 1 && block(starHolds ? "The bigger the star, the worse the over" : "Player overs by size of the line",
    dotChart({ title: "How often points overs hit", rows: m.prop_buckets, value: (r) => r.rate, lo: (r) => r.lo, hi: (r) => r.hi, ref: m.prop_buckets.reduce((a, r) => a + r.expect * r.n, 0) / m.prop_buckets.reduce((a, r) => a + r.n, 0), refName: "What the prices implied", color: "var(--s2)", unit: "went over", axis: "Opening points line" }),
    h("p", { class: "muted small" }, "Player lines on record: " + m.prop_periods.map(([a, b]) => { const f = (d) => day(d + "-15", { month: "short", year: "numeric" }); return a === b ? f(a) : `${f(a)} to ${f(b)}`; }).join(", ") + "."));

  const order = { yes: 0, opposite: 1, slight: 2, no: 3, small: 4 };
  const board = block("Every theory, tested",
    h("ul", { class: "rows theories" }, [...m.theories].sort((a, b) => order[a.verdict] - order[b.verdict]).map((t) => h("li", {},
      h("div", { class: "claim" }, h("strong", {}, t.claim), h("span", { class: "verdict " + t.verdict }, VERDICT[t.verdict])),
      h("div", {}, theoryResult(t)), h("span", { class: "sub" }, t.how)))),
    h("p", { class: "muted small" }, `A theory only "holds up" if the result is too big to be luck after allowing for the fact that ${m.theories.length} were tried.`));

  const lift = m.returns && m.returns.line;
  const back = m.returns && m.returns.rows && m.returns.rows.length > 0 && block("What players do after sitting out",
    h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Missed", "Points vs. usual", "Minutes vs. usual", "Games"].map((c, i) => h("th", { class: i ? "n" : null }, c)))),
      h("tbody", {}, m.returns.rows.map((r) => h("tr", {}, h("td", {}, r.label), h("td", { class: "n" }, signed(r.mean)), h("td", { class: "n" }, signed(r.minutes)), h("td", { class: "n" }, num(r.n)))),
        m.returns.stars && h("tr", {}, h("td", {}, "Any length, 20+ point scorers"), h("td", { class: "n" }, signed(m.returns.stars.mean)), h("td", { class: "n" }, signed(m.returns.stars.minutes)), h("td", { class: "n" }, num(m.returns.stars.n)))))),
    lift && h("p", {}, `Does the line move for it? Books opened the points line ${Math.abs(lift.back - lift.normal).toFixed(1)} points ${lift.back < lift.normal ? "lower" : "higher"} than they normally would, and the over hit ${pct(lift.over.rate)} of ${num(lift.n)} times.`));

  const ml = block("What machine learning found",
    h("p", {}, `A model studied 15 signals per game, including money, bets, line movement, TV and spread, and tried to predict when the crowd's team would lose the bet. Each month was predicted using only earlier games.`),
    h("p", {}, model.proven ? `It has beaten the break-even mark on games it had never seen: ${pct(best.tiers[1].rate, 1)} right on its stronger picks.`
      : `It got ${pct(best.tiers[0].rate, 1)} right on ${num(best.n)} games it had never seen. Making money takes ${pct(model.break_even, 1)}. If there were a repeatable pattern against the crowd in this data, it should have done better than a coin.`),
    h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Picks", "Right", "Likely range", "Games", "$100 on each"].map((c, i) => h("th", { class: i ? "n" : null }, c)))),
      h("tbody", {}, best.tiers.map((t) => h("tr", {}, h("td", {}, t.label), h("td", { class: "n" }, pct(t.rate, 1)), h("td", { class: "n" }, `${pct(t.lo)}–${pct(t.hi)}`), h("td", { class: "n" }, num(t.n)),
        h("td", { class: "n" }, (t.units < 0 ? "−$" : "+$") + num(Math.round(Math.abs(t.units) * 100)))))))));

  const tonight = m.tonight.length > 0 && block("The crowd's side in upcoming games",
    h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Game"), h("th", {}, "Crowd is on"), h("th", {}, "Similar past games"), h("th", { class: "n" }, "Model: crowd loses"))),
      h("tbody", {}, m.tonight.map((g) => h("tr", {}, h("td", {}, `${nick(g.away)} at ${nick(g.home)}`, h("div", { class: "muted small" }, day(g.date))), h("td", {}, `${nick(g.team)} ${spread(g.line)}`, h("div", { class: "muted small" }, `${g.money}% of money, ${g.tickets}% of bets`)),
        h("td", {}, g.like.n >= 20 ? `Lost the bet ${pct(1 - g.like.rate)} of ${num(g.like.n)}` : "Too few to say", g.like.n >= 20 && h("div", { class: "muted small" }, `lost outright ${pct(g.like.lost)}`)), h("td", { class: "n" }, pct(g.p_fail))))))),
    !model.proven && h("p", { class: "muted small" }, "The model has not beaten a coin flip, so treat its column as a curiosity."));

  const long = block("The long view", h("p", {}, `If the whole market leaned one way, favorites or overs would drift from 50% for years. Records here go back to 2011; 2022-23 is missing.`), seasonChart(m.seasons));
  const strange = block("The strangest games on record",
    h("p", {}, "Picked by an outlier search: heavy money on one team, odd line movement, and a bad miss. Strange is not proof of anything. Late injury news explains many of them."),
    h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Game", "Crowd was on", "Line moved", "Missed by"].map((c, i) => h("th", { class: i === 3 ? "n" : null }, c)))),
      h("tbody", {}, m.strange.map((g) => h("tr", {}, h("td", {}, `${nick(g.away)} ${g.as}, ${nick(g.home)} ${g.hs}`, h("div", { class: "muted small" }, day(g.date, { month: "short", day: "numeric", year: "numeric" }))),
        h("td", {}, nick(g.team), h("div", { class: "muted small" }, `${g.money}% of money, ${g.tickets}% of bets`)), h("td", {}, `${spread(g.opened)} to ${spread(g.line)}`), h("td", { class: "n" }, g.missed_by + " pts")))))));

  const proven = block("What has actually been proven",
    h("ul", { class: "rows" },
      row("Damon Jones, former player and coach", "Pleaded guilty in April 2026 to two counts of wire fraud conspiracy, and admitted using inside injury information for bets.", "https://www.espn.com/nba/story/_/id/48618707/ex-nba-player-damon-jones-1st-plead-guilty-gambling-case"),
      row("Jontay Porter, Raptors", "Banned by the NBA in April 2024 for tipping off bettors and leaving a game early. One $80,000 bet on him to underperform stood to win $1.1 million. He pleaded guilty that July.", "https://www.nba.com/news/jontay-porter-banned-from-nba"),
      row("Tim Donaghy, referee", "Pleaded guilty in 2007 to two federal charges tied to betting on NBA games and was sentenced to 15 months.", "https://en.wikipedia.org/wiki/2007_NBA_betting_scandal")),
    h("p", {}, "The two recent cases were about player stats and inside injury news. Game scores and spreads, which is what most of this page can test, would not have shown them."),
    h("p", { class: "muted small" }, "Others charged in the 2025 case have denied the allegations. This section was checked on December 24, 2026 and does not update itself."));

  const how = block("How this works",
    h("ul", { class: "rows" },
      row("Where the numbers come from", "Scores, injuries, rosters and player lines from ESPN. Betting splits from Action Network. Referees from NBA.com. Weather from Open-Meteo. Lines for 2011 to 2022 from an open archive on GitHub."),
      row("What a betting split is", "The share of bets and money that a group of sportsbooks reports. It is a sample of the market, and sportsbooks choose what they share."),
      row("What it cannot see", "Who placed a bet, private messages, or a single player easing off. It can find patterns, not motives."),
      row("Opening lines", "For 2023-24 they are the middle number across the sportsbooks ESPN has on file, so line movement that season is less exact.")));

  $("#market").replaceChildren(...[hero, calc, crowd, props, board, back, ml, tonight, long, strange, proven, how].filter(Boolean));
}

/* ---------- start ---------- */
function setTab(name, focus) {
  for (const t of ["games", "market"]) {
    const b = $("#tab-" + t), on = t === name;
    b.setAttribute("aria-selected", String(on)); b.tabIndex = on ? 0 : -1; $("#" + t).hidden = !on;
    if (on && focus) b.focus();
  }
}
for (const t of ["games", "market"]) {
  $("#tab-" + t).addEventListener("click", () => { history.replaceState(null, "", "#" + t); setTab(t); scrollTo(0, 0); });
  $("#tab-" + t).addEventListener("keydown", (e) => { if (e.key === "ArrowLeft" || e.key === "ArrowRight") { const o = t === "games" ? "market" : "games"; history.replaceState(null, "", "#" + o); setTab(o, true); } });
}
addEventListener("hashchange", () => setTab(location.hash === "#market" ? "market" : "games"));
setTab(location.hash === "#market" ? "market" : "games");

function ago(iso) {
  const min = Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000));
  return min < 2 ? "Updated just now" : min < 60 ? `Updated ${min} minutes ago` : min < 1440 ? `Updated ${plural(Math.round(min / 60), "hour")} ago` : `Updated ${plural(Math.round(min / 1440), "day")} ago`;
}
let stamp = null;
async function load() {
  const get = async (f) => { const r = await fetch(`data/${f}.json`, { cache: "no-cache" }); if (!r.ok) throw new Error(f); return r.json(); };
  const [facts, market, look, status] = await Promise.all(["facts", "market", "lookup", "status"].map(get));
  if (facts.updated === stamp) return;
  stamp = facts.updated; teams = facts.teams; theories = Object.fromEntries(market.theories.map((t) => [t.key, t]));
  renderGames(facts); renderMarket(market, look);
  $("#updated").textContent = ago(stamp);
  const bad = status.sources.filter((x) => !x.ok).map((x) => x.source);
  $("#sources").textContent = bad.length ? `Could not refresh on the last update: ${bad.join(", ")}.` : "All data sources answered on the last update.";
}
load().catch(() => { $("#updated").textContent = "Could not load the data"; $("#games").replaceChildren(h("p", { class: "empty" }, "The latest data did not load. Check your connection and refresh the page.")); });
setInterval(() => { if (stamp) $("#updated").textContent = ago(stamp); }, 60000);
setInterval(() => { if (!document.hidden) load().catch(() => {}); }, 15 * 60000);

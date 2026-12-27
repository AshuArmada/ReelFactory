/* Read-only polling; textContent keeps provider errors out of HTML execution. */
(function () {
  "use strict";
  var select = document.getElementById("debug-run");
  var live = document.getElementById("debug-live");
  var summary = document.getElementById("debug-summary");
  var events = document.getElementById("debug-events");
  var modelCalls = document.getElementById("debug-llm");
  var modelRows = document.getElementById("debug-llm-rows");
  var connection = document.getElementById("debug-connection");
  var runs = [];
  var lastKey = "";
  function draw() {
    var run = runs.find(function (r) { return r.id === select.value; }) || runs[0];
    var nextKey = run ? JSON.stringify(run) : "";
    if (nextKey === lastKey) return;
    lastKey = nextKey;
    var prevX = window.scrollX, prevY = window.scrollY;
    events.replaceChildren();
    modelRows.replaceChildren();
    modelCalls.hidden = true;
    if (!run) { summary.textContent = "No activity yet. Make a change or generate a script in the main tab."; return; }
    summary.textContent = run.status.toUpperCase() + " · " + run.seconds + "s · Reference " + run.id
      + (run.dropped ? " · " + run.dropped + " earlier events omitted" : "");
    run.events.forEach(function (row) {
      if (row.label === "LLM completion") {
        var tr = modelRows.insertRow();
        ["provider", "model", "input_tokens", "output_tokens", "reasoning_tokens", "latency_ms", "finish_reason"]
          .forEach(function (key) {
            var value = row.details[key];
            tr.insertCell().textContent = value == null || value === "" ? "-" : String(value);
          });
        modelCalls.hidden = false;
        return;
      }
      var li = document.createElement("li");
      var title = document.createElement("strong");
      title.textContent = "+" + row.elapsed + "s — " + row.label;
      var details = document.createElement("p");
      details.className = "hint";
      details.textContent = Object.entries(row.details).map(function (pair) { return pair[0] + ": " + pair[1]; }).join(" · ");
      li.append(title, details); events.append(li);
    });
    window.scrollTo({ left: prevX, top: prevY, behavior: "instant" });
  }
  select.addEventListener("change", draw);
  async function poll() {
    try {
      if (live.checked) {
        var response = await fetch("/debug/data", {cache: "no-store", signal: AbortSignal.timeout(8000)});
        if (!response.ok) throw new Error("Connection failed");
        runs = (await response.json()).runs;
        var selected = select.value;
        select.replaceChildren(new Option("Latest request", ""));
        runs.forEach(function (run) {
          select.add(new Option(run.started + " · " + run.route + " · " + run.status, run.id));
        });
        select.value = runs.some(function (r) { return r.id === selected; }) ? selected : "";
        connection.textContent = "Connected · refreshes every 2 seconds";
        draw();
      } else { connection.textContent = "Updates paused"; }
    } catch (_) { connection.textContent = "Cannot reach the app. Retrying…"; }
    window.setTimeout(poll, 2000);
  }
  poll();
}());

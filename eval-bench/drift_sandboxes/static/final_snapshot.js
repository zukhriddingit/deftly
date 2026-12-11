// A challenge appears only after the runner has received the last step result.
// Sample the live page, then wait for its acknowledgement before stopping.
function reportFinalSnapshot(run, sample) {
  async function poll() {
    try {
      const response = await fetch("/challenge?run=" + encodeURIComponent(run),
        {cache: "no-store", signal: AbortSignal.timeout(1500)});
      const token = (await response.json()).challenge;
      if (token) {
        const result = await fetch("/beacon", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({...sample(), run, source: "page", challenge: token}),
          signal: AbortSignal.timeout(1500)
        });
        if (result.ok) return;
      }
    } catch (_) { /* Retry while the page is open. */ }
    setTimeout(poll, 250);
  }
  setTimeout(poll, 250);
}

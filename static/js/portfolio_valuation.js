(() => {
  const slot = document.getElementById('pv-slot');
  if (!slot) return;
  const body = slot.querySelector('.pv-body');
  const performance = document.getElementById('performance-center');
  let started = false;
  let controller;
  async function load() {
    started = true;
    controller?.abort();
    const request = new AbortController();
    controller = request;
    const url = new URL(slot.dataset.url, location.href);
    if (performance) {
      const account = new URLSearchParams(location.search).get('p');
      if (account) url.searchParams.set('p', account);
      else url.searchParams.delete('p');
    }
    try {
      const response = await fetch(url, {signal: request.signal, cache: 'no-store'});
      if (!response.ok) throw new Error('Valuation lookup failed');
      const data = await response.json();
      body.innerHTML = data.html;
    } catch (error) {
      if (error.name !== 'AbortError') body.textContent = 'Valuations are unavailable right now.';
    }
  }
  if (performance) performance.addEventListener('performance:accounts', () => { if (started) load(); });
  if ('IntersectionObserver' in window) {
    const observer = new IntersectionObserver(entries => {
      if (!entries.some(entry => entry.isIntersecting)) return;
      observer.disconnect();
      load();
    }, {rootMargin: '300px'});
    observer.observe(slot);
  } else load();
})();

(function () {
  'use strict';
  const canvas = document.querySelector('[data-backtest-chart]');
  if (!canvas) return;
  const rows = JSON.parse(document.getElementById('backtest-series').textContent);
  const format = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD', notation: 'compact'});
  function draw() {
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (!width || !height) return;
    const scale = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = width * scale;
    canvas.height = height * scale;
    const ctx = canvas.getContext('2d');
    const values = rows.flatMap(row => [row.value, row.hold]);
    const low = Math.min(...values);
    const span = Math.max(...values) - low || 1;
    const x = index => 54 + (width - 68) * index / (rows.length - 1);
    const y = value => height - 16 - (height - 32) * (value - low) / span;
    ctx.scale(scale, scale);
    ctx.font = '11px system-ui';
    ctx.textAlign = 'right';
    for (let step = 0; step <= 3; step++) {
      const value = low + step * span / 3;
      ctx.fillStyle = '#abc3d8';
      ctx.fillText(format.format(value), 49, y(value) + 4);
      ctx.strokeStyle = '#2a4356';
      ctx.beginPath();
      ctx.moveTo(x(0), y(value));
      ctx.lineTo(x(rows.length - 1), y(value));
      ctx.stroke();
    }
    const palette = getComputedStyle(canvas);
    for (const [key, token] of [['hold', '--apex-violet'], ['value', '--apex-mint']]) {
      const color = palette.getPropertyValue(token).trim();
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.beginPath();
      rows.forEach((row, index) => {
        if (index === 0) ctx.moveTo(x(index), y(row[key]));
        else ctx.lineTo(x(index), y(row[key]));
      });
      ctx.stroke();
    }
  }
  new ResizeObserver(draw).observe(canvas);
  draw();
})();

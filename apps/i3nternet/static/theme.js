'use strict';
(() => {
  let saved;
  try { saved = localStorage.getItem('i3nternet-theme'); } catch {}
  let manual = saved === 'dark' || saved === 'light';
  function apply(dark) {
    document.documentElement.classList.toggle('theme-dark', dark);
    document.querySelector('meta[name="theme-color"]').content = dark ? '#000000' : '#f6f7ff';
    const button = document.getElementById('theme-toggle');
    if (button) {
      button.textContent = dark ? 'Light' : 'Dark';
      button.setAttribute('aria-label', dark ? 'Switch to light theme' : 'Switch to dark theme');
      button.setAttribute('aria-pressed', String(dark));
    }
  }
  apply(manual ? saved === 'dark' : true);
  document.addEventListener('DOMContentLoaded', () => {
    apply(document.documentElement.classList.contains('theme-dark'));
    document.getElementById('theme-toggle').addEventListener('click', () => {
      const dark = !document.documentElement.classList.contains('theme-dark');
      manual = true;
      try { localStorage.setItem('i3nternet-theme', dark ? 'dark' : 'light'); } catch {}
      apply(dark);
    });
  });
})();

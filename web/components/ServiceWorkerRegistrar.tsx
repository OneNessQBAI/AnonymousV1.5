'use client';

import { useEffect } from 'react';

/**
 * Register the service worker.
 *
 * The worker is registered after the page settles so it never competes
 * with the first paint of the console.
 */
export default function ServiceWorkerRegistrar() {
  useEffect(() => {
    if (typeof window === 'undefined') return;
    if (!('serviceWorker' in navigator)) return;

    // A service worker needs a secure context.  On a workstation that means
    // either https or a loopback host, which is where the platform runs.
    const loopback = ['localhost', '127.0.0.1', '[::1]', '::1'].includes(
      window.location.hostname,
    );
    if (window.location.protocol !== 'https:' && !loopback) return;

    const register = () => {
      navigator.serviceWorker.register('/sw.js').catch(() => {
        /* the console still works without the worker */
      });
    };
    if (document.readyState === 'complete') register();
    else window.addEventListener('load', register, { once: true });
  }, []);

  return null;
}

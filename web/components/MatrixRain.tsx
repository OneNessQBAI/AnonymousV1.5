'use client';

import { useEffect, useRef } from 'react';

/**
 * The falling character field behind the interface.
 *
 * It is deliberately quiet: low opacity, slow drift, and it pauses when the
 * tab is hidden so it never competes with the transcript for attention.
 */
export default function MatrixRain() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const context = canvas.getContext('2d');
    if (!context) return;

    const glyphs = 'アカサタナハマヤラワ0123456789ABCDEF<>/\\{}[]#$%&@';
    const fontSize = 14;
    let columns = 0;
    let drops: number[] = [];
    let frame = 0;
    let running = true;

    const resize = () => {
      canvas.width = window.innerWidth;
      canvas.height = window.innerHeight;
      columns = Math.floor(canvas.width / fontSize);
      drops = Array.from({ length: columns }, () => Math.random() * -50);
    };

    const draw = () => {
      if (!running) return;
      context.fillStyle = 'rgba(7, 9, 11, 0.08)';
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.font = `${fontSize}px monospace`;
      context.fillStyle = '#00ff9c';

      for (let index = 0; index < drops.length; index += 1) {
        const glyph = glyphs[Math.floor(Math.random() * glyphs.length)];
        const x = index * fontSize;
        const y = drops[index] * fontSize;
        context.fillText(glyph, x, y);
        if (y > canvas.height && Math.random() > 0.975) {
          drops[index] = 0;
        }
        drops[index] += 1;
      }
      frame = window.requestAnimationFrame(draw);
    };

    const onVisibility = () => {
      if (document.hidden) {
        running = false;
        window.cancelAnimationFrame(frame);
      } else if (!running) {
        running = true;
        frame = window.requestAnimationFrame(draw);
      }
    };

    resize();
    frame = window.requestAnimationFrame(draw);
    window.addEventListener('resize', resize);
    document.addEventListener('visibilitychange', onVisibility);

    return () => {
      running = false;
      window.cancelAnimationFrame(frame);
      window.removeEventListener('resize', resize);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, []);

  return <canvas ref={canvasRef} className="matrix-canvas" aria-hidden="true" />;
}

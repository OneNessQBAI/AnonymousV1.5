'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchVncStatus,
  fetchVmScreen,
  resetVmScreen,
  restartVmScreen,
} from '@/lib/api';
import type { VncStatus, VmScreenState } from '@/lib/types';

/**
 * The noVNC parameters.
 *
 * `path` is absolute on purpose: the noVNC page is served from `/vnc/`, and a
 * relative path would resolve against that directory instead of reaching the
 * proxy on the platform's own API.
 */
const VNC_PARAMS = [
  'autoconnect=1',
  'resize=scale',
  'reconnect=1',
  'reconnect_delay=1500',
  'show_dot=1',
  'view_clip=0',
  'compression=2',
  'quality=6',
  'path=/api/vnc/ws',
].join('&');

/**
 * The VM screen.
 *
 * The container runs Xvfb with x11vnc on it and a terminal tails the mission's
 * console log, so the operator can watch the same commands the console shows
 * land in a real Kali session.  The frame is noVNC's own viewer, proxied over
 * the platform's websocket.
 *
 * The screen can go black while the display is perfectly alive: the window
 * manager and the terminals start at the same moment, and a terminal the
 * manager missed is never drawn.  The reset button puts the windows back.
 */
export default function VmScreen() {
  const [status, setStatus] = useState<VncStatus | null>(null);
  const [screen, setScreen] = useState<VmScreenState | null>(null);
  const [resetting, setResetting] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [notice, setNotice] = useState('');
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const frameRef = useRef<HTMLIFrameElement | null>(null);

  const refresh = useCallback(() => {
    fetchVmScreen()
      .then((payload) => setScreen(payload))
      .catch(() => setScreen(null));
  }, []);

  /**
   * The right click on the screen.
   *
   * The viewer is served from this same origin, so the page can listen
   * inside the frame and take the right click for itself.  The event is
   * stopped there, which keeps the browser's own menu from opening over
   * the screen and keeps the guest from opening its menu underneath it:
   * the operator is working with the platform's console, not with the
   * machine's desktop.
   */
  useEffect(() => {
    const frame = frameRef.current;
    if (!frame) return;
    const attach = () => {
      let document_: Document | null = null;
      try {
        document_ = frame.contentDocument;
      } catch {
        return;
      }
      if (!document_) return;
      const onContext = (event: Event) => {
        const mouse = event as MouseEvent;
        mouse.preventDefault();
        mouse.stopPropagation();
        const bounds = frame.getBoundingClientRect();
        setMenu({
          x: Math.max(8, Math.min(mouse.clientX - bounds.left, bounds.width - 180)),
          y: Math.max(8, Math.min(mouse.clientY - bounds.top, bounds.height - 140)),
        });
      };
      document_.addEventListener('contextmenu', onContext, true);
      return () => document_.removeEventListener('contextmenu', onContext, true);
    };
    const detach = attach();
    return () => detach?.();
  }, [reloadKey]);

  // The menu closes on any click anywhere, and on the escape key.
  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close();
    };
    window.addEventListener('click', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('keydown', onKey);
    };
  }, [menu]);

  useEffect(() => {
    let cancelled = false;
    const poll = () => {
      fetchVncStatus()
        .then((payload) => {
          if (!cancelled) setStatus(payload);
        })
        .catch(() => {
          if (!cancelled) setStatus(null);
        });
      refresh();
    };
    poll();
    // The screen can go black while the page is open: the display is alive
    // but nothing is being drawn on it.  The state is polled so that the
    // notice appears on its own and the reset button can be used.
    const timer = window.setInterval(poll, 10000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [refresh]);

  const onReset = useCallback(async () => {
    setResetting(true);
    setNotice('');
    try {
      const result = await resetVmScreen();
      if (result.error) {
        setNotice(result.error);
      } else if (result.restored.length) {
        setNotice(`restored ${result.restored.length} window(s)`);
      } else {
        setNotice('the screen was already in order');
      }
    } catch (error) {
      setNotice(error instanceof Error ? error.message : String(error));
    } finally {
      setResetting(false);
      refresh();
    }
  }, [refresh]);

  const onRestart = useCallback(async () => {
    setRestarting(true);
    setMenu(null);
    setNotice('restarting the display');
    try {
      const result = await restartVmScreen();
      if (result.error) {
        setNotice(result.error);
      } else {
        setNotice(
          `the display was restarted - ${result.visible ?? 0} window(s) drawn`,
        );
        // The browser's connection to the old VNC server is gone, so the
        // frame is loaded again and it connects to the new one.
        setReloadKey((current) => current + 1);
      }
    } catch (error) {
      setNotice(error instanceof Error ? error.message : String(error));
    } finally {
      setRestarting(false);
      refresh();
    }
  }, [refresh]);

  const ready = Boolean(status?.available && status?.server);
  const label = ready
    ? 'kali display'
    : status
      ? status.reason || 'offline'
      : 'checking';

  // The screen is black when nothing is being drawn, and that is the state
  // the reset button exists for.
  const drawn = screen?.visible ?? 0;
  const total = screen?.windows.length ?? 0;
  const blank = Boolean(screen) && total > 0 && drawn === 0;

  return (
    <div className="panel vm-panel" style={{ flex: 1, minHeight: 0 }}>
      <div className="panel-head">
        <span className="accent">&gt;</span> vm screen
        <span style={{ marginLeft: 'auto' }}>
          {screen ? `${drawn}/${total} drawn` : label}
        </span>
        <div className="vm-actions">
          <button
            type="button"
            onClick={onReset}
            disabled={resetting || restarting}
            title="Put the windows back on the screen"
          >
            {resetting ? 'resetting' : 'reset screen'}
          </button>
          <button
            type="button"
            onClick={() => void onRestart()}
            disabled={restarting}
            title="Rebuild the whole display"
          >
            {restarting ? 'restarting' : 'restart screen'}
          </button>
        </div>
      </div>
      {notice ? <div className="vm-notice">{notice}</div> : null}
      {blank ? (
        <div className="vm-notice warn">
          nothing is being drawn on the display - press reset screen, or right
          click the screen and choose restart screen
        </div>
      ) : null}
      <div className="vm-body">
        {ready ? (
          <iframe
            key={reloadKey}
            ref={frameRef}
            title="Anonymous V1.5 VM screen"
            className="vm-frame"
            src={`${status?.url ?? '/vnc/vnc.html'}?${VNC_PARAMS}`}
            allow="clipboard-read; clipboard-write"
          />
        ) : (
          <div className="log-line system">
            <span className="log-agent" />
            <span className="log-text">
              {status
                ? status.reason || 'The VM screen is not available yet.'
                : 'Checking the VM screen...'}
            </span>
          </div>
        )}

        {menu ? (
          <div className="vm-menu" style={{ left: menu.x, top: menu.y }}>
            <div className="vm-menu-head">vm screen</div>
            <button
              type="button"
              onClick={() => void onRestart()}
              disabled={restarting}
            >
              {restarting ? 'restarting...' : 'restart screen'}
            </button>
            <button
              type="button"
              onClick={() => {
                setMenu(null);
                void onReset();
              }}
              disabled={resetting}
            >
              {resetting ? 'resetting...' : 'reset windows'}
            </button>
            <button
              type="button"
              onClick={() => {
                setMenu(null);
                setReloadKey((current) => current + 1);
              }}
            >
              reload view
            </button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

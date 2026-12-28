'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import {
  askCaptain,
  askCaptainConsole,
  deskFilesZipUrl,
  fetchDeskFiles,
  fetchTaskFiles,
  stopMission,
  taskFilesZipUrl,
  uploadDeskFile,
  uploadTaskFile,
} from '@/lib/api';
import type { ChatTurn, MissionFile } from '@/lib/types';

interface Props {
  /** The mission the Captain is answering for, if there is one. */
  taskId: string | null;
  /** Whether the operator has stopped this mission. */
  stopped: boolean;
  /** Called when the operator asks for the mission to be halted. */
  onStop: () => void;
  /** Whether the chat box is open. */
  open: boolean;
  /** Called when the operator opens or closes the chat box. */
  onToggle: () => void;
}

const POLL_MS = 4000;

/**
 * The Captain's chat box.
 *
 * It is open for the whole engagement, not only when something is broken,
 * because the operator's questions are part of the mission: "what is running
 * now", "which file holds the evidence", "stop the agents".  The answers come
 * from the Captain's own mission state, so they are available in
 * milliseconds even while every specialist is busy.
 *
 * The file desk is part of the same panel.  The operator can pull a file the
 * mission produced and push one of their own into the working directory,
 * where the agents will read it.  The whole set comes back as one zip when
 * one file at a time is not what is wanted.
 *
 * The box is also open *before* the first engagement and after the last
 * one.  With no mission running the Captain answers about the platform
 * itself - the corpus, the mode, the recent missions - so the box is never
 * a dead form.
 */
export default function CaptainChat({ taskId, stopped, onStop, open, onToggle }: Props) {
  const [draft, setDraft] = useState('');
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [files, setFiles] = useState<MissionFile[]>([]);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState('');
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const fileRef = useRef<HTMLInputElement | null>(null);

  const refreshFiles = useCallback(async () => {
    try {
      if (taskId) {
        const payload = await fetchTaskFiles(taskId);
        setFiles(payload.files ?? []);
      } else {
        const payload = await fetchDeskFiles();
        setFiles(payload.files ?? []);
      }
    } catch {
      /* the mission may not have produced anything yet */
    }
  }, [taskId]);

  useEffect(() => {
    if (!open) return;
    void refreshFiles();
    const handle = setInterval(() => {
      void refreshFiles();
    }, POLL_MS);
    return () => clearInterval(handle);
  }, [open, refreshFiles]);

  useEffect(() => {
    const body = bodyRef.current;
    if (body) body.scrollTop = body.scrollHeight;
  }, [turns, open]);

  const send = async () => {
    const question = draft.trim();
    if (!question || busy) return;
    setDraft('');
    setBusy(true);
    setNote('');
    setTurns((current) => [...current, { role: 'operator', content: question }]);
    try {
      // With a mission running the Captain answers about that mission; with
      // none running it answers about the platform.  Either way it answers.
      const reply = taskId
        ? await askCaptain(taskId, question)
        : await askCaptainConsole(question);
      if (reply.answer) {
        setTurns((current) => [...current, { role: 'captain', content: reply.answer }]);
      }
      if (reply.history?.length) setTurns(reply.history);
      if (reply.files) setFiles(reply.files);
    } catch (error) {
      setNote(String(error));
      setTurns((current) => [
        ...current,
        { role: 'captain', content: `I could not answer that: ${String(error)}` },
      ]);
    } finally {
      setBusy(false);
    }
  };

  const upload = async (file: File) => {
    setBusy(true);
    setNote('');
    try {
      const payload = taskId
        ? await uploadTaskFile(taskId, file)
        : await uploadDeskFile(file);
      setFiles(payload.files ?? []);
      setTurns((current) => [
        ...current,
        {
          role: 'captain',
          content: taskId
            ? `Received ${payload.file.name}. It is in the working directory.`
            : `Received ${payload.file.name}. It is on the desk and I will use it.`,
        },
      ]);
    } catch (error) {
      setNote(String(error));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = '';
    }
  };

  const halt = async () => {
    if (!taskId) return;
    setBusy(true);
    try {
      const result = await stopMission(taskId);
      setTurns((current) => [
        ...current,
        {
          role: 'captain',
          content: `Stopped. ${result.commands_stopped} running command(s) were halted; the transcript and the findings are kept.`,
        },
      ]);
      onStop();
    } catch (error) {
      setNote(String(error));
    } finally {
      setBusy(false);
    }
  };

  const zipUrl = taskId ? taskFilesZipUrl(taskId) : deskFilesZipUrl();

  return (
    <div className={`captain-chat ${open ? 'open' : ''}`}>
      {open ? (
        <div className="captain-chat-panel">
          <div className="panel-head">
            <span className="accent">&gt;</span> captain
            <span style={{ marginLeft: 'auto' }}>
              {turns.length} {turns.length === 1 ? 'turn' : 'turns'}
            </span>
            <button className="chat-close" onClick={onToggle} aria-label="Close the chat">
              ✕
            </button>
          </div>

          <div className="panel-body" ref={bodyRef} role="log" aria-live="polite">
            {turns.length === 0 ? (
              <div className="log-line system">
                <span className="log-agent" />
                <span className="log-text">
                  Ask me what is running, what was found, or which file holds the evidence.
                </span>
              </div>
            ) : null}
            {turns.map((turn, index) => (
              <div
                key={index}
                className={`log-line ${turn.role === 'operator' ? 'command' : 'plain'}`}
              >
                <span className="log-agent">
                  {turn.role === 'operator' ? 'you' : 'CAPTAIN'}
                </span>
                <span className="log-text">{turn.content}</span>
              </div>
            ))}
          </div>

          <div className="captain-chat-files">
            <div className="files-head">
              <span>{taskId ? 'mission files' : 'desk'}</span>
              <span className="files-count">({files.length})</span>
            </div>
            <div className="files-list">
              {files.length === 0 ? (
                <div className="file-row empty">
                  <span className="file-name">
                    {taskId ? 'nothing produced yet' : 'the desk is empty'}
                  </span>
                </div>
              ) : null}
              {files.slice(0, 12).map((file) => (
                <a key={file.name} className="file-row" href={file.url} download>
                  <span className="file-name">{file.name}</span>
                  <span className="file-size">{file.size}B</span>
                </a>
              ))}
            </div>
          </div>

          {note ? <div className="captain-chat-note">{note}</div> : null}

          <div className="captain-chat-actions">
            <input
              type="file"
              ref={fileRef}
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void upload(file);
              }}
              style={{ display: 'none' }}
              aria-label="Upload a file"
            />
            <button
              className="ghost"
              onClick={() => fileRef.current?.click()}
              disabled={busy}
              title="Put a file where the agents can read it"
            >
              UPLOAD
            </button>
            <a
              className="ghost as-button"
              href={zipUrl}
              download
              title="Download every file as one zip"
            >
              ZIP
            </a>
            <button
              className="danger"
              onClick={() => void halt()}
              disabled={busy || stopped || !taskId}
              title={
                taskId
                  ? 'Halt the agents on this mission'
                  : 'There is no mission to stop'
              }
            >
              STOP OP
            </button>
          </div>

          <div className="captain-chat-input">
            <input
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') void send();
              }}
              placeholder="ask the Captain"
              aria-label="Message the Captain"
            />
            <button onClick={() => void send()} disabled={busy || !draft.trim()}>
              ASK
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

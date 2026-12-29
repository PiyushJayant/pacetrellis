import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { formatDate } from '../lib/time';
import type { NoteDetail, SearchMatch, SearchResponse } from '../lib/types';
import { pathId } from '../lib/validators';
import { validNoteDetail, validSearchMatch } from '../lib/workspaceValidators';
import type { ConsoleController } from '../state/useConsoleState';
import { BatchCreateDialog } from './BatchCreateDialog';
import { FileTextIcon, SearchIcon } from './Icons';

export function SearchPanel({ ctrl }: { ctrl: ConsoleController }) {
  const disabled = ctrl.busy || !ctrl.trustedOrigin;
  const [matches, setMatches] = useState<SearchMatch[] | null>(null);
  const [selectedNote, setSelectedNote] = useState<NoteDetail | null>(null);
  const lastSearchRef = useRef<{ query: string; limit: number; semantic: boolean } | null>(null);
  const noteDialogRef = useRef<HTMLDialogElement>(null);
  const batchDialogRef = useRef<HTMLDialogElement>(null);

  const runSearch = useCallback(
    async (query: string, limit: number, semantic: boolean) => {
      const response = await ctrl.api<SearchResponse>(
        'context/search',
        { query, limit, semantic },
        false,
        (res) => {
          if (!res || typeof res !== 'object') return false;
          const items = (res as SearchResponse).matches;
          return (
            Array.isArray(items) &&
            items.length <= limit &&
            items.every(validSearchMatch) &&
            new Set(items.map((item) => item.note_id)).size === items.length &&
            (semantic || items.every((item) => item.source === 'lexical'))
          );
        },
        200,
        {
          handle403: (detail) =>
            detail === 'Semantic context search is disabled.'
              ? 'Semantic search is disabled on this workspace. Turn it off to run keyword search.'
              : undefined,
        },
      );
      lastSearchRef.current = { query, limit, semantic };
      setMatches(response.matches);
      return response.matches.length
        ? `Found ${response.matches.length} matching note${response.matches.length === 1 ? '' : 's'}.`
        : 'No matching notes found.';
    },
    [ctrl],
  );

  useEffect(() => {
    ctrl.registerRefreshHandler('notes', async () => {
      const last = lastSearchRef.current;
      if (!last) return 'Enter a search query to find notes.';
      return runSearch(last.query, last.limit, last.semantic);
    });
    return () => ctrl.registerRefreshHandler('notes', null);
  }, [ctrl, runSearch]);

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const query = String(form.get('query') ?? '').trim();
    const limit = Number(form.get('limit') ?? 5);
    const semantic = form.get('semantic') === 'on';
    if (!query || query.length > 256 || query.includes('\0')) {
      ctrl.notice('Enter a valid search query between 1 and 256 characters.', true);
      return;
    }
    if (!Number.isInteger(limit) || limit < 1 || limit > 10) {
      ctrl.notice('Result limit must be between 1 and 10.', true);
      return;
    }
    void ctrl.action(() => runSearch(query, limit, semantic));
  };

  const openNote = (noteId: number) => {
    void ctrl.action(async () => {
      const detail = await ctrl.api<NoteDetail>(
        'console/notes/' + pathId(noteId),
        undefined,
        false,
        (res) => validNoteDetail(res) && res.note_id === noteId,
      );
      flushSync(() => setSelectedNote(detail));
      noteDialogRef.current?.showModal();
    });
  };

  const tagList = selectedNote?.tags
    ? selectedNote.tags
        .split(',')
        .map((tag) => tag.trim())
        .filter(Boolean)
    : [];

  return (
    <section className="panel" aria-label="Notes workspace">
      <div className="between">
        <p className="section-lead">
          Search your saved notes and open any match to inspect its full content.
        </p>
        <button
          type="button"
          disabled={disabled}
          onClick={() => batchDialogRef.current?.showModal()}
        >
          Create tasks &amp; notes
        </button>
      </div>
      <form className="subcard" onSubmit={onSubmit}>
        <label htmlFor="search-query">Search notes</label>
        <div className="inline-controls">
          <input
            id="search-query"
            name="query"
            maxLength={256}
            placeholder="Search terms…"
            required
            disabled={disabled}
          />
          <button
            type="submit"
            className="primary icon-only"
            aria-label="Search"
            title="Search"
            disabled={disabled}
          >
            <SearchIcon />
          </button>
        </div>
        <details className="disclosure">
          <summary>Search options</summary>
          <div className="settings">
            <div>
              <label htmlFor="search-limit">Max results</label>
              <input
                id="search-limit"
                name="limit"
                type="number"
                min={1}
                max={10}
                defaultValue={5}
                required
                disabled={disabled}
              />
            </div>
            <div className="checkbox-slot">
              <label className="check-row" htmlFor="search-semantic">
                <input id="search-semantic" name="semantic" type="checkbox" disabled={disabled} />
                Include semantic search
              </label>
            </div>
          </div>
        </details>
      </form>
      {matches &&
        (!matches.length ? (
          <p>No note excerpts matched that query.</p>
        ) : (
          <ul className="data-list" aria-label="Search results">
            {matches.map((match) => (
              <li key={match.note_id} className="data-item">
                <div className="between">
                  <strong>
                    <bdi>{match.title}</bdi>
                  </strong>
                  <span className="badge">
                    {match.source} · {Math.round(match.score * 100)}%
                  </span>
                </div>
                <p className="excerpt">
                  <bdi>{match.excerpt}</bdi>
                </p>
                <div className="between">
                  <small>
                    Note #{match.note_id} · {formatDate(match.created_at)}
                  </small>
                  <button
                    type="button"
                    className="icon-btn"
                    disabled={disabled}
                    onClick={() => openNote(match.note_id)}
                  >
                    <FileTextIcon />
                    <span>Open note</span>
                  </button>
                </div>
              </li>
            ))}
          </ul>
        ))}
      <dialog
        ref={noteDialogRef}
        className="note-dialog"
        aria-labelledby="note-dialog-title"
        onClose={() => setSelectedNote(null)}
      >
        {selectedNote && (
          <>
            <h2 id="note-dialog-title">
              <bdi>{selectedNote.title}</bdi>
            </h2>
            <small>
              Note #{selectedNote.note_id} · Created {formatDate(selectedNote.created_at)}
            </small>
            {tagList.length > 0 && (
              <div className="row tag-list" aria-label="Note tags">
                {tagList.map((tag, index) => (
                  <span key={`${tag}-${index}`} className="badge badge-muted">
                    <bdi>{tag}</bdi>
                  </span>
                ))}
              </div>
            )}
            <p className="note-body">
              <bdi>{selectedNote.content}</bdi>
            </p>
            <div className="row">
              <button
                type="button"
                className="primary"
                autoFocus
                onClick={() => noteDialogRef.current?.close()}
              >
                Close
              </button>
            </div>
          </>
        )}
      </dialog>
      <BatchCreateDialog
        ctrl={ctrl}
        dialogRef={batchDialogRef}
        defaultKind="create_note"
        heading="Create tasks & notes"
      />
    </section>
  );
}

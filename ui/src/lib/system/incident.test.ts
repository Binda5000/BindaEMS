import { expect, it } from 'vitest';
import {
	filenameFromDisposition,
	fromLocalInput,
	incidentRange,
	incidentUrl,
	localStamp,
	rangeError,
	toLocalInput,
	vmCommand
} from './incident';

const NOW = new Date('2026-12-05T19:00:00Z');
const MIN = 60_000;

it('„stunde“ ergibt [jetzt − 1 h, jetzt]', () => {
	const range = incidentRange('stunde', NOW);
	expect(range.von.getTime()).toBe(NOW.getTime() - 60 * MIN);
	expect(range.bis).toEqual(NOW);
});

it('„tag“ ergibt [jetzt − 24 h, jetzt]', () => {
	const range = incidentRange('tag', NOW);
	expect(range.von.getTime()).toBe(NOW.getTime() - 24 * 60 * MIN);
	expect(range.bis).toEqual(NOW);
});

it('„um“ ergibt ±30 min um den Zeitpunkt, ohne Zeitpunkt um jetzt', () => {
	const at = new Date('2026-12-05T12:00:00Z');
	const range = incidentRange('um', NOW, at);
	expect(range.von.toISOString()).toBe('2026-12-05T11:30:00.000Z');
	expect(range.bis.toISOString()).toBe('2026-12-05T12:30:00.000Z');
	expect(incidentRange('um', NOW).bis.getTime()).toBe(NOW.getTime() + 30 * MIN);
});

it('„frei“ nimmt die beiden Zeiten, fehlende fallen auf die letzte Stunde zurück', () => {
	const from = new Date('2026-12-01T00:00:00Z');
	const to = new Date('2026-12-02T00:00:00Z');
	expect(incidentRange('frei', NOW, undefined, from, to)).toEqual({ von: from, bis: to });
	expect(incidentRange('frei', NOW).von.getTime()).toBe(NOW.getTime() - 60 * MIN);
});

it('rangeError prüft Reihenfolge und höchstens 7 Tage', () => {
	const von = new Date('2026-12-01T00:00:00Z');
	const week = 7 * 24 * 60 * MIN;
	expect(rangeError({ von, bis: new Date(von.getTime() + week) })).toBeNull();
	expect(rangeError({ von, bis: new Date(von.getTime() + week + MIN) })).toBe('Höchstens 7 Tage.');
	expect(rangeError({ von, bis: von })).toBe('Das Ende muss nach dem Anfang liegen.');
	expect(rangeError({ von: NOW, bis: von })).toBe('Das Ende muss nach dem Anfang liegen.');
	expect(rangeError({ von: new Date(NaN), bis: von })).toBe('Anfang und Ende angeben.');
});

it('incidentUrl nimmt UTC mit Z und kodiert die Notiz', () => {
	const range = incidentRange('stunde', NOW);
	expect(incidentUrl(range)).toBe(
		'/api/incident?von=2026-12-05T18%3A00%3A00.000Z&bis=2026-12-05T19%3A00%3A00.000Z'
	);
	expect(incidentUrl(range, ' Ladung stoppt & Zähler ')).toMatch(
		/&notiz=Ladung%20stoppt%20%26%20Z%C3%A4hler$/
	);
	expect(incidentUrl(range, '  ')).not.toContain('notiz');
});

it('zeigt die Zeiten lokal für den Befehl auf der VM', () => {
	const range = { von: new Date(2026, 11, 5, 18, 0), bis: new Date(2026, 11, 5, 19, 5) };
	expect(localStamp(range.von)).toBe('2026-12-05 18:00');
	expect(vmCommand(range)).toBe('./vorfall.sh "2026-12-05 18:00" "2026-12-05 19:05"');
});

it('wandelt Werte des Feldes datetime-local hin und zurück', () => {
	const date = new Date(2026, 0, 2, 3, 4);
	expect(toLocalInput(date)).toBe('2026-01-02T03:04');
	expect(fromLocalInput('2026-01-02T03:04')).toEqual(date);
	expect(fromLocalInput('')).toBeUndefined();
	expect(fromLocalInput('kaputt')).toBeUndefined();
});

it('liest den Dateinamen aus Content-Disposition', () => {
	expect(
		filenameFromDisposition('attachment; filename="bindaems-vorfall-2026-12-05-1800-bis-1900.zip"')
	).toBe('bindaems-vorfall-2026-12-05-1800-bis-1900.zip');
	expect(filenameFromDisposition("attachment; filename*=UTF-8''v%C3%A4.zip")).toBe('vä.zip');
	expect(filenameFromDisposition('attachment; filename=a.zip')).toBe('a.zip');
	expect(filenameFromDisposition(null)).toBe('bindaems-vorfall.zip');
	expect(filenameFromDisposition('attachment')).toBe('bindaems-vorfall.zip');
});

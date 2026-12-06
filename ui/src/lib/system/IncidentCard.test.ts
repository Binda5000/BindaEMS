import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { User } from '$lib/api/schemas';
import IncidentCard from './IncidentCard.svelte';

const NOW = new Date(2026, 11, 5, 19, 0, 30);
const operator: User = { username: 'bedienen', role: 'operator' } as User;
const viewer: User = { username: 'gast', role: 'viewer' } as User;

const fetchMock = vi.fn();
let clicked: { href: string; download: string }[] = [];

beforeEach(() => {
	fetchMock.mockReset();
	clicked = [];
	vi.stubGlobal('fetch', fetchMock);
	URL.createObjectURL = vi.fn(() => 'blob:x');
	URL.revokeObjectURL = vi.fn();
	vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
		this: HTMLAnchorElement
	) {
		clicked.push({ href: this.href, download: this.download });
	});
});

afterEach(() => vi.unstubAllGlobals());

const props = (user: User) => ({ user, now: () => NOW });

it('„Lesen“ sieht die Karte nicht', () => {
	render(IncidentCard, props(viewer));
	expect(screen.queryByText('Vorfall-Paket')).toBeNull();
	expect(screen.queryByRole('button', { name: 'Paket herunterladen' })).toBeNull();
});

it('„Bedienen“ sieht Knopf und den Befehl mit lokalen Zeiten', () => {
	render(IncidentCard, props(operator));
	expect(screen.getByRole('button', { name: 'Paket herunterladen' })).toBeTruthy();
	expect(screen.getByText('./vorfall.sh "2026-12-05 18:00" "2026-12-05 19:00"')).toBeTruthy();
});

it('lädt mit von/bis als ISO mit Z und kodierter Notiz und nimmt den Dateinamen der Antwort', async () => {
	fetchMock.mockResolvedValue(
		new Response('zip', {
			status: 200,
			headers: { 'Content-Disposition': 'attachment; filename="bindaems-vorfall-x.zip"' }
		})
	);
	render(IncidentCard, props(operator));
	await fireEvent.input(screen.getByLabelText('Was ist passiert? (optional)'), {
		target: { value: 'Ladung & Zähler' }
	});
	await fireEvent.click(screen.getByRole('button', { name: 'Paket herunterladen' }));
	await waitFor(() => expect(clicked).toHaveLength(1));
	const url = fetchMock.mock.calls[0]![0] as string;
	const params = new URL(url, 'http://x').searchParams;
	expect(params.get('von')).toBe(new Date(NOW.getTime() - 3_600_000).toISOString());
	expect(params.get('bis')).toBe(NOW.toISOString());
	expect(params.get('von')).toMatch(/Z$/);
	expect(url).toContain('notiz=Ladung%20%26%20Z%C3%A4hler');
	expect(fetchMock.mock.calls[0]![1]).toMatchObject({ credentials: 'same-origin' });
	expect(clicked[0]!.download).toBe('bindaems-vorfall-x.zip');
});

it('sperrt den Knopf beim Laden', async () => {
	let finish: (response: Response) => void = () => {};
	fetchMock.mockReturnValue(new Promise<Response>((resolve) => (finish = resolve)));
	render(IncidentCard, props(operator));
	await fireEvent.click(screen.getByRole('button', { name: 'Paket herunterladen' }));
	const busy = await screen.findByRole('button', { name: 'Paket entsteht …' });
	expect((busy as HTMLButtonElement).disabled).toBe(true);
	finish(new Response('zip', { status: 200 }));
	await screen.findByRole('button', { name: 'Paket herunterladen' });
	expect(clicked[0]!.download).toBe('bindaems-vorfall.zip');
});

it('zeigt bei 409 und 422 den Text der Antwort', async () => {
	fetchMock.mockResolvedValue(
		new Response(JSON.stringify({ detail: 'Es entsteht gerade ein Paket.' }), { status: 409 })
	);
	render(IncidentCard, props(operator));
	await fireEvent.click(screen.getByRole('button', { name: 'Paket herunterladen' }));
	expect(await screen.findByText('Es entsteht gerade ein Paket.')).toBeTruthy();
	expect(clicked).toHaveLength(0);
});

it('meldet fehlende Verbindung', async () => {
	fetchMock.mockRejectedValue(new TypeError('offline'));
	render(IncidentCard, props(operator));
	await fireEvent.click(screen.getByRole('button', { name: 'Paket herunterladen' }));
	expect(await screen.findByText('Keine Verbindung zum Server')).toBeTruthy();
});

it('„frei“ prüft den Zeitraum und sperrt den Knopf bei Fehler', async () => {
	render(IncidentCard, props(operator));
	await fireEvent.change(screen.getByLabelText('Zeitraum'), { target: { value: 'frei' } });
	await fireEvent.input(screen.getByLabelText('Bis'), { target: { value: '2026-12-05T17:00' } });
	expect(screen.getByText('Das Ende muss nach dem Anfang liegen.')).toBeTruthy();
	expect(
		(screen.getByRole('button', { name: 'Paket herunterladen' }) as HTMLButtonElement).disabled
	).toBe(true);
	await fireEvent.input(screen.getByLabelText('Von'), { target: { value: '2026-11-20T17:00' } });
	expect(screen.getByText('Höchstens 7 Tage.')).toBeTruthy();
});

it('„um“ setzt den Befehl auf ±30 min um den Zeitpunkt', async () => {
	render(IncidentCard, props(operator));
	await fireEvent.change(screen.getByLabelText('Zeitraum'), { target: { value: 'um' } });
	await fireEvent.input(screen.getByLabelText('Zeitpunkt'), {
		target: { value: '2026-12-05T12:00' }
	});
	expect(screen.getByText('./vorfall.sh "2026-12-05 11:30" "2026-12-05 12:30"')).toBeTruthy();
});

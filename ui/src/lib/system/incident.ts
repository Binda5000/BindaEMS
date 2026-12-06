// Vorfall-Paket: Zeitraum der Karte, Adresse des Downloads und Befehl für die VM
export type Preset = 'stunde' | 'um' | 'tag' | 'frei';

export interface Range {
	von: Date;
	bis: Date;
}

export const PRESETS: { value: Preset; label: string }[] = [
	{ value: 'stunde', label: 'letzte Stunde' },
	{ value: 'um', label: '±30 min um Zeitpunkt' },
	{ value: 'tag', label: 'letzte 24 h' },
	{ value: 'frei', label: 'frei' }
];

export const MAX_NOTE = 500;
export const FALLBACK_FILENAME = 'bindaems-vorfall.zip';
const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const MAX_SPAN_MS = 7 * 24 * HOUR_MS;

/** Zeitraum der Voreinstellung; „um“ nimmt `at` (sonst jetzt), „frei“ nimmt `from` und `to`. */
export function incidentRange(preset: Preset, now: Date, at?: Date, from?: Date, to?: Date): Range {
	const t = now.getTime();
	switch (preset) {
		case 'stunde':
			return { von: new Date(t - HOUR_MS), bis: now };
		case 'tag':
			return { von: new Date(t - 24 * HOUR_MS), bis: now };
		case 'um': {
			const c = (at ?? now).getTime();
			return { von: new Date(c - 30 * MINUTE_MS), bis: new Date(c + 30 * MINUTE_MS) };
		}
		case 'frei':
			return { von: from ?? new Date(t - HOUR_MS), bis: to ?? now };
	}
}

/** Meldung, wenn der Zeitraum nicht geht; sonst `null`. */
export function rangeError(range: Range): string | null {
	const von = range.von.getTime();
	const bis = range.bis.getTime();
	if (Number.isNaN(von) || Number.isNaN(bis)) return 'Anfang und Ende angeben.';
	if (von >= bis) return 'Das Ende muss nach dem Anfang liegen.';
	if (bis - von > MAX_SPAN_MS) return 'Höchstens 7 Tage.';
	return null;
}

/** Adresse des Downloads: Zeiten in UTC mit `Z`, Notiz URL-kodiert (nur wenn nicht leer). */
export function incidentUrl(range: Range, note?: string): string {
	let url = `/api/incident?von=${encodeURIComponent(range.von.toISOString())}&bis=${encodeURIComponent(range.bis.toISOString())}`;
	const text = note?.trim();
	if (text) url += `&notiz=${encodeURIComponent(text)}`;
	return url;
}

const two = (n: number) => String(n).padStart(2, '0');

/** „2026-12-05 18:00“ in Ortszeit des Browsers (so nimmt vorfall.sh die Zeiten) */
export function localStamp(date: Date): string {
	return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())} ${two(date.getHours())}:${two(date.getMinutes())}`;
}

/** Befehl für die VM mit den eingesetzten Zeiten */
export function vmCommand(range: Range): string {
	return `./vorfall.sh "${localStamp(range.von)}" "${localStamp(range.bis)}"`;
}

/** Wert für `<input type="datetime-local">` (Ortszeit) */
export function toLocalInput(date: Date): string {
	return localStamp(date).replace(' ', 'T');
}

/** Wert eines `<input type="datetime-local">` als Zeitpunkt; leer oder ungültig: `undefined` */
export function fromLocalInput(value: string): Date | undefined {
	if (!value) return undefined;
	const date = new Date(value);
	return Number.isNaN(date.getTime()) ? undefined : date;
}

/** Dateiname aus `Content-Disposition`, sonst `bindaems-vorfall.zip` */
export function filenameFromDisposition(header: string | null): string {
	const star = header?.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
	if (star?.[1]) {
		try {
			return decodeURIComponent(star[1].trim());
		} catch {
			// weiter mit filename=
		}
	}
	const plain = header?.match(/filename\s*=\s*"?([^";]+)"?/i);
	const name = plain?.[1]?.trim().replace(/[/\\]/g, '_');
	return name || FALLBACK_FILENAME;
}

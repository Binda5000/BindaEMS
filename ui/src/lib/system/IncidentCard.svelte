<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import type { User } from '$lib/api/schemas';
	import { NETWORK_ERROR, responseText } from '$lib/api/errors';
	import Card from '$lib/components/Card.svelte';
	import Notice from '$lib/components/Notice.svelte';
	import { canOperate } from '$lib/roles';
	import {
		filenameFromDisposition,
		fromLocalInput,
		incidentRange,
		incidentUrl,
		MAX_NOTE,
		PRESETS,
		rangeError,
		toLocalInput,
		vmCommand,
		type Preset
	} from './incident';

	interface Props {
		user: User | null | undefined;
		/** Uhr; die Tests setzen eine feste */
		now?: () => Date;
	}

	const REVOKE_MS = 40_000;
	const MINUTE_MS = 60_000;

	let { user, now: clock = () => new Date() }: Props = $props();
	// die Uhr ändert sich nicht, während die Karte steht
	const now = untrack(() => clock);

	const uid = $props.id();
	let preset = $state<Preset>('stunde');
	let note = $state('');
	let tick = $state(now());
	// Voreinstellungen der Felder: „um“ eine halbe Stunde zurück, „frei“ die letzte Stunde
	let atInput = $state(toLocalInput(new Date(now().getTime() - 30 * MINUTE_MS)));
	let fromInput = $state(toLocalInput(new Date(now().getTime() - 60 * MINUTE_MS)));
	let toInput = $state(toLocalInput(now()));
	let busy = $state(false);
	let failure = $state<string | null>(null);

	onMount(() => {
		const clock = setInterval(() => (tick = now()), 30_000);
		return () => clearInterval(clock);
	});

	function currentRange(at: Date) {
		return incidentRange(
			preset,
			at,
			fromLocalInput(atInput),
			fromLocalInput(fromInput),
			fromLocalInput(toInput)
		);
	}

	const range = $derived(currentRange(tick));
	const problem = $derived(rangeError(range));
	const command = $derived(problem ? null : vmCommand(range));

	async function download() {
		// frisch rechnen: „letzte Stunde“ endet jetzt, nicht beim letzten Takt der Anzeige
		const fresh = currentRange(now());
		const error = rangeError(fresh);
		if (error) {
			failure = error;
			return;
		}
		busy = true;
		failure = null;
		try {
			const response = await fetch(incidentUrl(fresh, note), { credentials: 'same-origin' });
			if (!response.ok) {
				let detail: unknown;
				try {
					detail = ((await response.json()) as { detail?: unknown }).detail;
				} catch {
					detail = undefined;
				}
				failure = responseText(response.status, detail);
				return;
			}
			const blob = await response.blob();
			const url = URL.createObjectURL(blob);
			const link = document.createElement('a');
			link.href = url;
			link.download = filenameFromDisposition(response.headers.get('Content-Disposition'));
			link.click();
			// Safari/iOS und manche Firefox brechen den Download ab, wenn die Adresse sofort fällt
			setTimeout(() => URL.revokeObjectURL(url), REVOKE_MS);
		} catch {
			failure = NETWORK_ERROR;
		} finally {
			busy = false;
		}
	}
</script>

{#if canOperate(user)}
	<Card title="Vorfall-Paket">
		<p class="intro">
			Lädt alle Werte eines Zeitraums als eine Datei herunter, für die Fehlersuche mit Claude. Ohne
			Passwörter und Tokens.
		</p>
		<form
			onsubmit={(event) => {
				event.preventDefault();
				void download();
			}}
		>
			<label>
				Zeitraum
				<select bind:value={preset}>
					{#each PRESETS as option (option.value)}
						<option value={option.value}>{option.label}</option>
					{/each}
				</select>
			</label>
			{#if preset === 'um'}
				<label>
					Zeitpunkt
					<input type="datetime-local" bind:value={atInput} />
				</label>
			{:else if preset === 'frei'}
				<label>
					Von
					<input type="datetime-local" bind:value={fromInput} />
				</label>
				<label>
					Bis
					<input type="datetime-local" bind:value={toInput} />
				</label>
			{/if}
			<label>
				Was ist passiert? (optional)
				<textarea bind:value={note} rows="2" maxlength={MAX_NOTE}></textarea>
			</label>
			{#if problem}
				<Notice level="error">{problem}</Notice>
			{/if}
			{#if failure}
				<Notice level="error">{failure}</Notice>
			{/if}
			<p>
				<button type="submit" class="primary" disabled={busy || problem !== null}>
					{busy ? 'Paket entsteht …' : 'Paket herunterladen'}
				</button>
			</p>
		</form>
		{#if command}
			<p class="muted hint" id="{uid}-hint">
				Die Logs von core und app sind nur im Paket aus dem Befehl auf der VM:
			</p>
			<code aria-describedby="{uid}-hint">{command}</code>
		{/if}
	</Card>
{/if}

<style>
	.intro {
		margin: 0 0 0.75rem;
	}

	form {
		display: grid;
		gap: 0.75rem;
		max-width: 28rem;
	}

	label {
		display: grid;
		gap: 0.25rem;
		font-weight: 600;
	}

	form p {
		margin: 0;
	}

	.hint {
		margin: 1rem 0 0.25rem;
	}

	code {
		display: block;
		padding: 0.5rem 0.75rem;
		border: 1px solid var(--border);
		border-radius: 8px;
		background: var(--surface-2);
		overflow-x: auto;
		white-space: nowrap;
		user-select: all;
	}
</style>

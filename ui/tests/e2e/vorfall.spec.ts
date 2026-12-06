import { expect, test } from '@playwright/test';
import { login, watchPage } from './helpers';

test.use({ timezoneId: 'Europe/Vienna' });

test('Bedienen lädt das Vorfall-Paket auf der Seite System herunter', async ({ page }) => {
	const watch = watchPage(page);
	await login(page, 'bedienen');
	await page.goto('/system');
	const card = page
		.locator('section')
		.filter({ has: page.getByRole('heading', { level: 2, name: 'Vorfall-Paket' }) });
	// die Uhr des Demo-Backends steht auf dem 09.10.2026, 08:00 UTC: ein fester, freier Zeitraum davor
	await card.getByLabel('Zeitraum').selectOption('frei');
	await card.getByLabel('Von').fill('2026-10-09T06:00');
	await card.getByLabel('Bis').fill('2026-10-09T07:00');
	await expect(
		card.getByText('./vorfall.sh "2026-10-09 06:00" "2026-10-09 07:00"', { exact: true })
	).toBeVisible();

	const download = page.waitForEvent('download');
	await card.getByLabel('Was ist passiert? (optional)').fill('Test aus dem Browser');
	await card.getByRole('button', { name: 'Paket herunterladen' }).click();
	expect((await download).suggestedFilename()).toMatch(/^bindaems-vorfall-.*\.zip$/);
	await expect(card.getByRole('button', { name: 'Paket herunterladen' })).toBeEnabled();
	expect(watch.cspViolations).toEqual([]);
	expect(watch.errors).toEqual([]);
});

test('Lesen sieht die Karte Vorfall-Paket nicht', async ({ page }) => {
	await login(page, 'gast');
	await page.goto('/system');
	await expect(page.getByRole('heading', { level: 2, name: 'Komponenten' })).toBeVisible();
	await expect(page.getByRole('heading', { level: 2, name: 'Vorfall-Paket' })).toHaveCount(0);
});

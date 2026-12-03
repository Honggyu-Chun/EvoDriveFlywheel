const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const [playwright, output, origin, run, attempt, digest, event] = process.argv.slice(2);
const { chromium } = require(playwright);
const base = `${origin}/api/evaluation/${run}/${attempt}/${digest}`;
const review = `${base}/review?event_id=${encodeURIComponent(event)}`;
const video = `${base}/evidence/fixture.mp4`;
const url = `${origin}/evaluation-review?${new URLSearchParams({ run, attempt, sha: digest })}`;

async function text(page, selector, value) {
  await page.waitForFunction(([target, expected]) => document.querySelector(target)?.textContent.includes(expected), [selector, value]);
}

async function browserChecks() {
  const context = await chromium.launchPersistentContext(path.join(output, 'chrome-profile'), {
    executablePath: '/usr/bin/google-chrome', ignoreHTTPSErrors: true, viewport: { width: 1380, height: 1000 },
    args: ['--disable-gpu', '--disable-dev-shm-usage', '--disable-background-networking', '--disable-breakpad', '--no-first-run'],
  });
  try {
    const page = context.pages()[0];
    const errors = [];
    page.on('pageerror', (error) => errors.push(String(error)));
    const anonymous = await page.request.get(video, { headers: { Range: 'bytes=0-127' } });
    assert.equal(anonymous.status(), 401);
    await page.goto(url);
    await page.locator('#username').fill(process.env.FIXTURE_TEST_USERNAME);
    await page.locator('#password').fill(process.env.FIXTURE_TEST_PASSWORD);
    await page.getByRole('button', { name: '로그인' }).click();
    await text(page, '#review-state', '미검수');
    assert.ok(await page.locator('#fixture-notice').isVisible());
    const cookie = (await context.cookies()).find((item) => item.name === '__Host-evo-review');
    assert.ok(cookie?.secure && cookie.httpOnly && cookie.sameSite === 'Strict');
    const range = await page.request.get(video, { headers: { Range: 'bytes=0-127' } });
    assert.equal(range.status(), 206);
    assert.match(range.headers()['content-range'], /^bytes 0-127\/\d+$/);
    assert.equal((await range.body()).length, 128);
    await text(page, '#frame-state', 'World Frame 12');
    await page.locator('#next-event').click();
    await text(page, '#review-state', '미검수 · 증거 부족');
    assert.ok(await page.locator('#seek-event').isDisabled());
    await page.locator('#previous-event').click();
    await text(page, '#event-time', '발생 1.500초');
    await page.locator('#seek-event').click();
    await page.waitForFunction(() => Math.abs(document.querySelector('#player').currentTime - 0.1) < 0.001);
    await page.locator('#play-clip').click();
    await page.waitForFunction(() => {
      const v = document.querySelector('#player');
      return v.played.length > 0 && v.played.end(0) > 0.1;
    });
    await page.getByRole('button', { name: '근거 Frame 11' }).click();
    await text(page, '#frame-state', 'World Frame 11');
    await page.waitForFunction(() => {
      const v = document.querySelector('#player');
      return v.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA && !v.seeking && Math.abs(v.currentTime - 0.05) < 0.001;
    });
    const pixel = await page.locator('#player').evaluate((player) => {
      const canvas = document.createElement('canvas');
      canvas.width = player.videoWidth; canvas.height = player.videoHeight;
      const ctx = canvas.getContext('2d');
      ctx.drawImage(player, 0, 0);
      return [...ctx.getImageData(8, 8, 1, 1).data].slice(0, 3);
    });
    assert.ok(pixel.every((value, index) => Math.abs(value - [39,58,79][index]) <= 5), `Wrong decoded frame pixel ${pixel}`);
    await text(page, '#prediction-state', '실제 적용 예측 pred:1 / 이 시점에 생성된 예측 pred:4, pred:5');
    await page.screenshot({ path: path.join(output, 'evaluation-replay-chrome.png'), fullPage: true });

    const originalVersions = await (await page.request.get(`${origin}/api/versions`)).json();
    const alternate = await context.newPage();
    await alternate.goto(url);
    await text(alternate, '#review-state', '미검수');
    await alternate.getByRole('button', { name: '근거 Frame 11' }).click();
    await text(alternate, '#prediction-state', '실제 적용 예측 pred:1');
    await alternate.locator('#judgment').selectOption('confirm');
    const choices = await page.locator('#judgment option').allTextContents();
    assert.deepEqual(new Set(choices.slice(1)), new Set([
      '자동 진단에 동의', '일부 수정', '추가 원인 후보', 'False Positive', '중요한 미탐지 이벤트', 'Evidence 부족', '판단 보류',
    ]));
    await page.locator('#judgment').selectOption('confirm');
    await page.locator('#save-review').click();
    await text(page, '#review-message', '합성 테스트 검수 1판을 저장했습니다.');
    const staleResponse = alternate.waitForResponse((response) => response.url() === `${base}/review` && response.request().method() === 'POST');
    await alternate.locator('#save-review').click();
    assert.equal((await staleResponse).status(), 409);
    assert.ok(await alternate.locator('#save-review').isDisabled());
    await alternate.locator('#reload-review').click();
    await text(alternate, '#review-state', '검수 기록 1판');
    await alternate.locator('#judgment').selectOption('add_cause');
    await alternate.locator('#cause-list input[value="SPEED_PLANNING_SUSPECTED"]').check();
    await alternate.locator('#save-review').click();
    await text(alternate, '#review-message', '합성 테스트 검수 2판을 저장했습니다.');
    const current = await (await alternate.request.get(review)).json();
    assert.deepEqual(current.history.map((row) => row.review_revision), [1, 2]);
    assert.equal(current.history[1].previous_revision, 1);
    assert.equal(current.history[1].changes.judgment.previous, 'confirm');
    assert.equal(current.history[1].automatic_diagnosis.rule_version, 'fixture-rule/v1');
    assert.deepEqual(current.automatic_diagnosis.automatic_diagnosis.candidate_causes, ['CONTROL_SUSPECTED']);
    assert.ok(current.history.every((row) => row.record_scope === 'synthetic_test' && !row.expert_eligible && !row.statistics_eligible));
    await alternate.getByText('검수 판본과 변경 이력').click();
    await alternate.screenshot({ path: path.join(output, 'evaluation-review-history-chrome.png'), fullPage: true });
    const expertise = await page.request.post(`${origin}/api/versions/preview`, { data: { splits: { [run]: 'train' }, revision: 0 } });
    assert.equal(expertise.status(), 400);
    assert.deepEqual(await (await page.request.get(`${origin}/api/versions`)).json(), originalVersions);
    assert.deepEqual(errors, []);
    const report = {
      browser: await page.evaluate(() => navigator.userAgent), manifest_sha256: digest,
      unauthenticated_media: anonymous.status(), authenticated_range: range.status(), content_range: range.headers()['content-range'],
      occurrence_pts_us: 100000, source_frame: 11, confirmed_presented_pts_us: 50000,
      evidence_clip_played: true,
      decoded_pixel_rgb: pixel,
      applied_prediction: 'pred:1', generated_predictions: ['pred:4','pred:5'],
      stale_review: 409, review_revisions: current.history.map((row) => row.review_revision), expert_preview: expertise.status(),
      statistics_eligible: false, record_scope: 'synthetic_test',
    };
    fs.writeFileSync(path.join(output, 'chrome-verification.json'), JSON.stringify(report, null, 2) + '\n', { flag: 'wx' });
    process.stdout.write(JSON.stringify(report, null, 2) + '\n');
  } finally {
    await context.close();
  }
}

browserChecks().catch((error) => { console.error(error); process.exitCode = 1; });

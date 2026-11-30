"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const app = require("../dashboard/app.js");

const NOW = Date.parse("2026-11-29T20:00:00Z");
const check = (minutesAgo, status="unavailable", extra={}) => ({
  timestamp:new Date(NOW-minutesAgo*60_000).toISOString(),status,...extra
});

test("health thresholds use the real latest check timestamp", () => {
  assert.equal(app.monitorHealth([check(6)],NOW).state,"Active");
  assert.equal(app.monitorHealth([check(8)],NOW).state,"En retard");
  assert.equal(app.monitorHealth([check(16)],NOW).state,"Interrompue");
  assert.equal(app.monitorHealth([],NOW).state,"Impossible à déterminer");
});

test("an isolated check error remains separate from product unavailability", () => {
  const stats=app.monitorHealth([check(5,"unavailable"),check(2,"error",{error:"timeout"})],NOW);
  assert.equal(stats.state,"Active · dernière tentative en erreur");
  assert.equal(stats.latest.status,"error");
  assert.equal(stats.lastSuccess.status,"unavailable");
  assert.equal(stats.consecutive,1);
});

test("feed freshness uses generated_at rather than browser fetch time", () => {
  assert.equal(app.feedFreshness(new Date(NOW-12*60_000).toISOString(),NOW).tone,"good");
  assert.equal(app.feedFreshness(new Date(NOW-13*60_000).toISOString(),NOW).tone,"warning");
  assert.equal(app.feedFreshness(new Date(NOW-21*60_000).toISOString(),NOW).tone,"bad");
  assert.equal(app.feedFreshness(null,NOW).age,null);
});

test("daily and hourly buckets are bounded and include only matching checks", () => {
  const rows=[check(20,"available"),check(25*60,"error"),check(4_000*60,"unavailable")];
  const hours=app.groupChecks(rows,"1",NOW);
  assert.equal(hours.buckets.length,24);
  assert.equal(hours.selected.length,1);
  const days=app.groupChecks(rows,"90",NOW);
  assert.ok(days.buckets.length<=90);
  assert.equal(days.selected.length,2);
});

test("notification events distinguish detection from confirmed Telegram sends", () => {
  const rows=[check(10,"error"),check(9,"error"),check(8,"error"),check(5,"unavailable"),check(2,"available",{price:349.99,confidence:"high"})];
  const events=app.notificationEvents(rows,[
    {type:"notification_prepared",timestamp:new Date(NOW-4*60_000).toISOString()},
    {type:"notification_send_attempted",timestamp:new Date(NOW-3*60_000).toISOString(),attempts:1}
  ]);
  assert.ok(events.some(event=>event.type==="repeated-errors"));
  assert.ok(events.some(event=>event.type==="recovery"));
  assert.ok(events.some(event=>event.type==="availability"));
  assert.ok(events.some(event=>event.type==="telegram-prepared"));
  assert.ok(events.some(event=>event.type==="telegram-attempted"));
  assert.equal(events.some(event=>event.type==="telegram-confirmed"),false);
});

test("notification content is HTML-escaped at rendering boundaries", () => {
  assert.equal(app.escapeHTML(`<img src=x onerror='x'>`),"&lt;img src=x onerror=&#39;x&#39;&gt;");
  assert.equal(app.formatPrice(350),"350,00 €");
  assert.equal(app.formatPrice(undefined),"—");
});

test("public feed schema rejects malformed checks and strips invalid rows", () => {
  assert.throws(()=>app.validateFeed({checks:{}}),/liste checks/);
  const clean=app.validateFeed({generated_at:"2026-11-29T20:00:00Z",checks:[null,{status:"error"},{attempt:2}],notifications:"bad"});
  assert.equal(clean.checks.length,1);
  assert.equal(clean.notifications.length,0);
});

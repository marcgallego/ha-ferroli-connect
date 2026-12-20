# Changelog

## [0.12.1](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.12.0...v0.12.1) (2026-12-20)


### Bug Fixes

* night temperature from older versions kept when Configure is saved again ([#30](https://github.com/marcgallego/ha-ferroli-connect/issues/30)) ([ddeb52c](https://github.com/marcgallego/ha-ferroli-connect/commit/ddeb52c9c90d9cf1cfdc4b71c143b2e1fe4e5910))

## [0.12.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.11.0...v0.12.0) (2026-12-17)


### Features

* Day and night temperatures, block temperatures and waking up with phone alarms ([#28](https://github.com/marcgallego/ha-ferroli-connect/issues/28)) ([2de5cd2](https://github.com/marcgallego/ha-ferroli-connect/commit/2de5cd2dc8e357910f844a931e50a143476ddcd7))

## [0.11.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.10.0...v0.11.0) (2026-12-14)


### ⚠ BREAKING CHANGES

* Heating state sensor, remove sleep mode ([#25](https://github.com/marcgallego/ha-ferroli-connect/issues/25))

### Features

* Heating state sensor, remove sleep mode ([#25](https://github.com/marcgallego/ha-ferroli-connect/issues/25)) ([5bd31ff](https://github.com/marcgallego/ha-ferroli-connect/commit/5bd31ff7c3c084538e9796c17751f0963833fb92))


### Bug Fixes

* location warnings no longer lost on every restart ([#26](https://github.com/marcgallego/ha-ferroli-connect/issues/26)) ([c27c6ab](https://github.com/marcgallego/ha-ferroli-connect/commit/c27c6ab2a9c2dc5431b9a02a35e32529c66e614b))

## [0.10.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.9.1...v0.10.0) (2026-12-14)


### Features

* heating water temperature from the outside temperature ([#23](https://github.com/marcgallego/ha-ferroli-connect/issues/23)) ([6a30196](https://github.com/marcgallego/ha-ferroli-connect/commit/6a30196e8360c895ec72157a40be0b94ecb9c407))

## [0.9.1](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.9.0...v0.9.1) (2026-12-14)


### Bug Fixes

* don't warn about a phone that is only offline for a while ([#21](https://github.com/marcgallego/ha-ferroli-connect/issues/21)) ([ababb29](https://github.com/marcgallego/ha-ferroli-connect/commit/ababb29a7a6eb39eb8cfa108d6e2048d58027986))

## [0.9.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.8.0...v0.9.0) (2026-12-14)


### Features

* alerts for boiler errors, low pressure, battery, cold house and more ([#19](https://github.com/marcgallego/ha-ferroli-connect/issues/19)) ([13e7606](https://github.com/marcgallego/ha-ferroli-connect/commit/13e76069013ea9a099dc5e266ade8f99d4a5f36c))

## [0.8.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.7.0...v0.8.0) (2026-12-14)


### Features

* warn in Repairs about what coming home needs ([#17](https://github.com/marcgallego/ha-ferroli-connect/issues/17)) ([bc7647b](https://github.com/marcgallego/ha-ferroli-connect/commit/bc7647b521e6287bde9031ff639574746ca390f7))

## [0.7.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.6.0...v0.7.0) (2026-12-14)


### Features

* heat up before arriving when someone heads home ([#15](https://github.com/marcgallego/ha-ferroli-connect/issues/15)) ([ddbe78b](https://github.com/marcgallego/ha-ferroli-connect/commit/ddbe78b639c467d2fb166be4f076ecff8bf9aa31))

## [0.6.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.5.3...v0.6.0) (2026-12-14)


### ⚠ BREAKING CHANGES

* the eco preset and eco temperature option are removed; outside the schedule and while asleep the thermostat uses the new night temperature (default 17 °C), and Home/Away assist now switches heating off.

### Features

* off when nobody is home, night temperature and sleep mode ([#11](https://github.com/marcgallego/ha-ferroli-connect/issues/11)) ([3fa7483](https://github.com/marcgallego/ha-ferroli-connect/commit/3fa7483aab42d8206dfb799d3f018def47ade940))

## [0.5.3](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.5.2...v0.5.3) (2026-12-14)


### Bug Fixes

* a temperature you set no longer jumps back for a few seconds ([#12](https://github.com/marcgallego/ha-ferroli-connect/issues/12)) ([22085c0](https://github.com/marcgallego/ha-ferroli-connect/commit/22085c05f71efce759d1a5553f22c6da58786542))

## [0.5.2](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.5.1...v0.5.2) (2026-12-14)


### Bug Fixes

* shorter, clearer text in the options screen ([#9](https://github.com/marcgallego/ha-ferroli-connect/issues/9)) ([80207b2](https://github.com/marcgallego/ha-ferroli-connect/commit/80207b2451465ba6da904ad78be4f77803fb802d))

## [0.5.1](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.5.0...v0.5.1) (2026-12-14)


### Bug Fixes

* show changes straight away and keep them over stale cloud values ([#7](https://github.com/marcgallego/ha-ferroli-connect/issues/7)) ([c98915f](https://github.com/marcgallego/ha-ferroli-connect/commit/c98915f5bfe8585452c7ef27027cde6fc6cc0ef2))

## [0.5.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.4.0...v0.5.0) (2026-12-14)


### Features

* schedule run by Home Assistant with learned preheat ([#5](https://github.com/marcgallego/ha-ferroli-connect/issues/5)) ([c85fe66](https://github.com/marcgallego/ha-ferroli-connect/commit/c85fe66c617eaec9b95a09e303c9d3f1c02f2803))

## [0.4.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.3.0...v0.4.0) (2026-12-14)


### ⚠ BREAKING CHANGES

* Nest-like thermostat: heat/off, eco and Home/Away assist ([#3](https://github.com/marcgallego/ha-ferroli-connect/issues/3))

### Features

* Nest-like thermostat: heat/off, eco and Home/Away assist ([#3](https://github.com/marcgallego/ha-ferroli-connect/issues/3)) ([0b8500e](https://github.com/marcgallego/ha-ferroli-connect/commit/0b8500ed5ea904249e333ad924b0387f164e3098))

## [0.3.0](https://github.com/marcgallego/ha-ferroli-connect/compare/v0.2.0...v0.3.0) (2026-12-11)


### Features

* weekly schedule, holiday mode, instant updates and more ([#1](https://github.com/marcgallego/ha-ferroli-connect/issues/1)) ([e964779](https://github.com/marcgallego/ha-ferroli-connect/commit/e964779c0d98be193798ebb6a83c1b71039694c1))

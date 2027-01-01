# Changelog

## 0.1.0 (2027-01-01)


### Features

* **adopt:** countersign adopt ([#47](https://github.com/gfvioli/countersign/issues/47)) ([fa524b4](https://github.com/gfvioli/countersign/commit/fa524b4f7751e54b8e580d99754fe7fa5c1e5b6b)), refs [#16](https://github.com/gfvioli/countersign/issues/16)
* bootstrap countersign (agent workflow skeleton, guardrails, verified bot commits) ([fe1fb3a](https://github.com/gfvioli/countersign/commit/fe1fb3a6fab7622f3caf8490a29e215fe661a264))
* **git-agent:** refuse commits and pushes that change protected paths ([#59](https://github.com/gfvioli/countersign/issues/59)) ([05d7d56](https://github.com/gfvioli/countersign/commit/05d7d56144f34ca57b91ab3d83ded0d130b569ae)), refs [#31](https://github.com/gfvioli/countersign/issues/31)
* **git-agent:** resolve the bot identity and token through countersign ([#36](https://github.com/gfvioli/countersign/issues/36)) ([c0e7287](https://github.com/gfvioli/countersign/commit/c0e7287bf0e7e7a631ba5cbda7d19c8c5c77363e)), refs [#10](https://github.com/gfvioli/countersign/issues/10)
* **guard:** generalize the guard and run countersign's own from the install ([#33](https://github.com/gfvioli/countersign/issues/33)) ([e91aa04](https://github.com/gfvioli/countersign/commit/e91aa04d97682fd01fbc411a4a8df4973c40394f)), refs [#7](https://github.com/gfvioli/countersign/issues/7)
* **guard:** give locked_paths their own overridable rule ([#57](https://github.com/gfvioli/countersign/issues/57)) ([bf578dc](https://github.com/gfvioli/countersign/commit/bf578dccd99514fce127bf327c62e47f9eb7d79f)), refs [#31](https://github.com/gfvioli/countersign/issues/31)
* **guard:** locked_paths, extra_engines dispatch, protected policy file ([#38](https://github.com/gfvioli/countersign/issues/38)) ([50e36c6](https://github.com/gfvioli/countersign/commit/50e36c6d8fe75dc4ad23dd8cf7ce72d83d5e3ba5)), refs [#30](https://github.com/gfvioli/countersign/issues/30)
* **guardrails,signing:** add evergreen workflow skeleton and human-vs-agent signing isolation ([bdec86c](https://github.com/gfvioli/countersign/commit/bdec86cea984ca0ffa140120464fd5c80d03beff))
* **guardrails:** route rebase, cherry-pick, revert, merge, am and pull through git agent ([f4f63b8](https://github.com/gfvioli/countersign/commit/f4f63b8dc7f16377680835f64e66cc72bfccc2d4))
* **identity:** config, resolver, identity list, token and exec ([#35](https://github.com/gfvioli/countersign/issues/35)) ([18afbad](https://github.com/gfvioli/countersign/commit/18afbad9501dff13ff556400341e61b243a23065)), refs [#9](https://github.com/gfvioli/countersign/issues/9)
* **identity:** countersign identity add human ([#39](https://github.com/gfvioli/countersign/issues/39)) ([aa61d46](https://github.com/gfvioli/countersign/commit/aa61d46d1241daa1b0bbbec08d88e352f76ea817))
* **identity:** identity add agent (manifest flow), scope, grant, rotate-key, remove ([#40](https://github.com/gfvioli/countersign/issues/40)) ([2107332](https://github.com/gfvioli/countersign/commit/210733215f55cd0502237a11b296f31c630e18f9)), refs [#13](https://github.com/gfvioli/countersign/issues/13)
* **identity:** identity import (legacy migration) and doctor ([#42](https://github.com/gfvioli/countersign/issues/42)) ([c7cc2b4](https://github.com/gfvioli/countersign/commit/c7cc2b4d965db0782bac491fa1584a70c0c4d94e)), refs [#14](https://github.com/gfvioli/countersign/issues/14)
* **override:** signed, expiring guard overrides and their audit trail ([#52](https://github.com/gfvioli/countersign/issues/52)) ([1142aa7](https://github.com/gfvioli/countersign/commit/1142aa7b724fc25c6cd9035572eb2a0ae29984ef)), refs [#21](https://github.com/gfvioli/countersign/issues/21)
* **package:** make countersign installable with uv tool install ([#29](https://github.com/gfvioli/countersign/issues/29)) ([b52cced](https://github.com/gfvioli/countersign/commit/b52cced55fbf2f394c8219122667d3140ca9bfa2))
* **policy:** CI policy engine for provenance, DCO, PR titles and ADR status ([#48](https://github.com/gfvioli/countersign/issues/48)) ([b95394a](https://github.com/gfvioli/countersign/commit/b95394aa9b67803709cc80e8c90dd8ca5be29e6c))
* **policy:** run the policy checks on every pull request ([#62](https://github.com/gfvioli/countersign/issues/62)) ([b19b953](https://github.com/gfvioli/countersign/commit/b19b953dc9d9f0ba5d31b1d6d95beeae3fa4238d))
* **presence:** passphrase-signed presence proofs for human-only commands ([#37](https://github.com/gfvioli/countersign/issues/37)) ([a8590e7](https://github.com/gfvioli/countersign/commit/a8590e773e677e2c3a26e615716984aef2dceae1)), refs [#11](https://github.com/gfvioli/countersign/issues/11)
* **signing:** add git-agent-push to mint GitHub-Verified bot commits via App token ([d03cec9](https://github.com/gfvioli/countersign/commit/d03cec9708dcec91b4d3c57e13b247f188b6a006))
* **templates:** keep session handovers local ([#68](https://github.com/gfvioli/countersign/issues/68)) ([01284b5](https://github.com/gfvioli/countersign/commit/01284b5c142a6a7b5190f7ba6b7a9d995b112f52)), refs [#66](https://github.com/gfvioli/countersign/issues/66)
* **templates:** managed templates, .countersign.toml schema and the lock ([#46](https://github.com/gfvioli/countersign/issues/46)) ([a384852](https://github.com/gfvioli/countersign/commit/a3848521481266be2edb1e9993c61dbb74319751)), refs [#15](https://github.com/gfvioli/countersign/issues/15)
* **update:** countersign update, status and eject ([#55](https://github.com/gfvioli/countersign/issues/55)) ([9b296a2](https://github.com/gfvioli/countersign/commit/9b296a25ee036561c618a643abbc8aac79826677)), refs [#17](https://github.com/gfvioli/countersign/issues/17)
* **update:** open the update's pull request with --open-pr ([#71](https://github.com/gfvioli/countersign/issues/71)) ([73ec31e](https://github.com/gfvioli/countersign/commit/73ec31ea3f8dcfa78619bccf01e6823ff5d17241)), refs [#54](https://github.com/gfvioli/countersign/issues/54)


### Bug Fixes

* **guard:** list every rule in `countersign guard rules` ([#70](https://github.com/gfvioli/countersign/issues/70)) ([38bdd20](https://github.com/gfvioli/countersign/commit/38bdd20d719286d33782d65f8d70686d8b27bd51)), refs [#63](https://github.com/gfvioli/countersign/issues/63)
* **guard:** only flag writes where one simple command writes a protected path ([#50](https://github.com/gfvioli/countersign/issues/50)) ([ea4f944](https://github.com/gfvioli/countersign/commit/ea4f944261965f56d78cfe8d371b4cb60c800c37)), refs [#49](https://github.com/gfvioli/countersign/issues/49)
* **guardrails:** protect the App credentials directory of every agent identity ([236346a](https://github.com/gfvioli/countersign/commit/236346ad69c4ef370b6754d3a11584aa2d0f3e8e))
* **identity:** import and add human work with an anchor another tool created ([#43](https://github.com/gfvioli/countersign/issues/43)) ([d335ee2](https://github.com/gfvioli/countersign/commit/d335ee20eb1731ffcb6822dd7b55a0a462fd1e68))
* **identity:** read the trust anchor's key past allowed_signers options ([#44](https://github.com/gfvioli/countersign/issues/44)) ([25db869](https://github.com/gfvioli/countersign/commit/25db869f55a6e06a718b08e7205df152bc43fea9))
* **project:** say "reinstall" when the policy is newer than the tool ([#69](https://github.com/gfvioli/countersign/issues/69)) ([6da77ad](https://github.com/gfvioli/countersign/commit/6da77ad119caa80ad9d82458ba1cf19b3f6999b9)), refs [#67](https://github.com/gfvioli/countersign/issues/67)
* refresh the guard's hash in .countersign.lock after [#55](https://github.com/gfvioli/countersign/issues/55) ([#56](https://github.com/gfvioli/countersign/issues/56)) ([868c820](https://github.com/gfvioli/countersign/commit/868c8205d1dcfd2d19549dd2b88fb946006b5adb))

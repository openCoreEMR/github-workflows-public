# Changelog

## [1.10.1](https://github.com/openCoreEMR/github-workflows-public/compare/1.10.0...1.10.1) (2026-12-22)


### Bug Fixes

* **release-please-auto-merge:** judge a PR at its settled branch head ([08ebf0a](https://github.com/openCoreEMR/github-workflows-public/commit/08ebf0a135d4d46439bbd94284ee8bd235b43090))

## [1.10.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.9.0...1.10.0) (2026-12-18)


### Features

* **release-please:** add an auto-merge workflow for release PRs ([4eabf4c](https://github.com/openCoreEMR/github-workflows-public/commit/4eabf4c2b1d6cf19f69f09be2f826fcb98a4692f))


### Bug Fixes

* **release-please-auto-merge:** close six review findings on the check ([f7bb293](https://github.com/openCoreEMR/github-workflows-public/commit/f7bb293811ae5d84da93308512bc0ac15e1d33f3))
* **release-please-auto-merge:** close the in-PR review's findings ([2bcb28c](https://github.com/openCoreEMR/github-workflows-public/commit/2bcb28cb448c9fa195fc00df8e3fc0eb761fbf6d))
* **release-please-auto-merge:** contain every error while judging a PR ([598e8ef](https://github.com/openCoreEMR/github-workflows-public/commit/598e8ef421161b893376a939c65f7090a24a62bb))
* **release-please-auto-merge:** dequeue a refused release PR ([b880029](https://github.com/openCoreEMR/github-workflows-public/commit/b880029b79c61aaaf343273dc255643efae1715c))
* **release-please-auto-merge:** judge a release PR by parsing its files ([594df06](https://github.com/openCoreEMR/github-workflows-public/commit/594df06718b68f1817e3731d853906b05174b81c))
* **release-please-auto-merge:** move a uv.lock row only as a component ([d0f9c79](https://github.com/openCoreEMR/github-workflows-public/commit/d0f9c79068f42e0678d8a4af8c7a516d9ec1e6ce))
* **release-please-auto-merge:** split patch text on newline only ([e73dc3c](https://github.com/openCoreEMR/github-workflows-public/commit/e73dc3cd153c1ba6f185a0fffcddd13570b0cc66))
* **release-please-auto-merge:** tie each version file to its component ([1789fbb](https://github.com/openCoreEMR/github-workflows-public/commit/1789fbb2d568a40c62dba79f3eb3a6da9cc76976))
* **release-please:** anchor the auto-merge check to release versions ([66f32d3](https://github.com/openCoreEMR/github-workflows-public/commit/66f32d3e7e6e5b2d903e9192e1293734a31b68fd))
* **release-please:** approve only a fully listed, unmoved release head ([c255a87](https://github.com/openCoreEMR/github-workflows-public/commit/c255a87b667088cb67cb79585d2a315fd8398c6f))
* **release-please:** refuse a dependency pinned to the release version ([647c5a1](https://github.com/openCoreEMR/github-workflows-public/commit/647c5a19743396f70c649ed7d302753c1818574f))
* **release-please:** tighten what the auto-merge job approves ([d8f5910](https://github.com/openCoreEMR/github-workflows-public/commit/d8f5910a342a6c73a7b91da5cbc4454707f6e28d))

## [1.9.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.8.0...1.9.0) (2026-12-17)


### Features

* **release-please:** fail, not fall back, when a named environment gives no App token ([d46c30a](https://github.com/openCoreEMR/github-workflows-public/commit/d46c30a0670eb6d261e2006e67782e0bf87cda07))
* **release-please:** run the job in an environment the caller names ([714277c](https://github.com/openCoreEMR/github-workflows-public/commit/714277c96fdbe2aa142d22e26490c6166460dbc1))


### Bug Fixes

* **release-please:** pass the environment secret by name, pin by SHA, check the App ([89dc0d8](https://github.com/openCoreEMR/github-workflows-public/commit/89dc0d857677bae47c656c95f10f81d9fced8ca3))
* **release-please:** require the expected App with an environment, describe the key as passed ([63f26e6](https://github.com/openCoreEMR/github-workflows-public/commit/63f26e6ea74347cd567af54290472b2e7f0bbc0e))


### Documentation

* **release-please:** say a main-only environment protects the key as main does ([313a922](https://github.com/openCoreEMR/github-workflows-public/commit/313a922b0af19c7451eef2cb206305c1864dfb8f))

## [1.8.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.7.0...1.8.0) (2026-12-16)


### Features

* **actionlint:** run kjanat/actionlint v1.17.1 from release binary ([44a200c](https://github.com/openCoreEMR/github-workflows-public/commit/44a200c72396299020a14ec5e516b64fdd30c6c5))

## [1.7.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.6.0...1.7.0) (2026-12-10)


### Features

* **base-image-digests:** add workflow to refresh base image digests ([7ba9d30](https://github.com/openCoreEMR/github-workflows-public/commit/7ba9d3081e1e477c861ca4e68149c9ab2cdd22c9))

## [1.6.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.5.0...1.6.0) (2026-12-09)


### Features

* **vendor-contracts:** add workflow to track vendor API changes ([322c763](https://github.com/openCoreEMR/github-workflows-public/commit/322c763fada3bcc48c6dcabae5d3d96fac0b987b))


### Bug Fixes

* **vendor-contracts:** address CodeRabbit CLI review findings ([41090fe](https://github.com/openCoreEMR/github-workflows-public/commit/41090fef4519fb527e8fcbe3dd35369a9966c3fc))
* **vendor-contracts:** address CodeRabbit in-PR review comments ([2b36361](https://github.com/openCoreEMR/github-workflows-public/commit/2b363618898483839f7f8865288a020588f3a8d1))
* **vendor-contracts:** answer round-5 review on workflow ([994b2ff](https://github.com/openCoreEMR/github-workflows-public/commit/994b2fff184f85021a91b0b4fef6bce9f09b9575))
* **vendor-contracts:** cut PR-branch reuse and fix review findings ([736c787](https://github.com/openCoreEMR/github-workflows-public/commit/736c7877674eac921f4b2fe8af081e94148848ea))
* **vendor-contracts:** error on broken or truncated downloads ([bddee0e](https://github.com/openCoreEMR/github-workflows-public/commit/bddee0e7111eee6d0a584f3176d44a63264973b5))
* **vendor-contracts:** keep pull request titles under 256 characters ([b1a54f9](https://github.com/openCoreEMR/github-workflows-public/commit/b1a54f9e0b3cd7581227fca1ea17e35539850784))
* **vendor-contracts:** log failure details and run all tests directly ([79ac18e](https://github.com/openCoreEMR/github-workflows-public/commit/79ac18e22722953ebfe0612f26dfe7afa408dfd2))

## [1.5.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.4.1...1.5.0) (2026-12-04)


### Features

* **opentofu:** add private-module-sources input for octo-sts ([6bb8d62](https://github.com/openCoreEMR/github-workflows-public/commit/6bb8d6298363737c6e37e766935e7efe38aa7b14))

## [1.4.1](https://github.com/openCoreEMR/github-workflows-public/compare/1.4.0...1.4.1) (2026-12-01)


### Bug Fixes

* **deps:** bump openCoreEMR/release-please-action ([6bb52b0](https://github.com/openCoreEMR/github-workflows-public/commit/6bb52b07aafd944aa1e3844504efadc3850a2c5e))

## [1.4.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.3.0...1.4.0) (2026-11-30)


### Features

* **php-composer-script:** default php-version to 8.4 ([3c993bb](https://github.com/openCoreEMR/github-workflows-public/commit/3c993bb6c455930f2473e9ddd4c7e8197ee7e02d))
* **php-tests:** default the PHP matrix to ["8.4","8.5"] ([b212868](https://github.com/openCoreEMR/github-workflows-public/commit/b2128687e17b2736bd256e4b14e0fbc86ad0c841))

## [1.3.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.2.5...1.3.0) (2026-11-24)


### Features

* **conventional-pr-title:** allow the deploy type by default ([7bee8b7](https://github.com/openCoreEMR/github-workflows-public/commit/7bee8b7b37ae4a7eb96afe0b3573809ff03930fd))


### Bug Fixes

* **deps:** bump openCoreEMR/release-please-action ([776008c](https://github.com/openCoreEMR/github-workflows-public/commit/776008c2f09309375d22ad871ca4c37a6e5e7497))

## [1.2.5](https://github.com/openCoreEMR/github-workflows-public/compare/1.2.4...1.2.5) (2026-11-18)


### Bug Fixes

* **actionlint:** build with the latest stable Go instead of go.mod ([48d8144](https://github.com/openCoreEMR/github-workflows-public/commit/48d8144dfb59db849a5d259ae56dcc1a01b0d1c4))

## [1.2.4](https://github.com/openCoreEMR/github-workflows-public/compare/1.2.3...1.2.4) (2026-11-17)


### Bug Fixes

* **deps:** bump openCoreEMR/release-please-action ([ed46773](https://github.com/openCoreEMR/github-workflows-public/commit/ed46773a3e122bf0f926a4b79d35b7a83e909d82))

## [1.2.3](https://github.com/openCoreEMR/github-workflows-public/compare/1.2.2...1.2.3) (2026-11-12)


### Bug Fixes

* **deps:** bump openCoreEMR/release-please-action ([1b1be90](https://github.com/openCoreEMR/github-workflows-public/commit/1b1be909728ce2fa4e1cdd25e241f55dcf3f13e2))

## [1.2.2](https://github.com/openCoreEMR/github-workflows-public/compare/1.2.1...1.2.2) (2026-11-06)


### Bug Fixes

* **deps:** change Dependabot commit prefix from chore(ci) to fix(deps) ([dcd0af3](https://github.com/openCoreEMR/github-workflows-public/commit/dcd0af3b8e3168093ed97184018ae696bdcc285c))

## [1.2.1](https://github.com/openCoreEMR/github-workflows-public/compare/1.2.0...1.2.1) (2026-10-24)


### Bug Fixes

* **release-please:** queue overlapping runs to prevent branch races ([46e2e1e](https://github.com/openCoreEMR/github-workflows-public/commit/46e2e1e5f1952e6b7c35b94e3cf7aef862d82171))

## [1.2.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.1.2...1.2.0) (2026-10-23)


### Features

* add a reusable OpenTofu checks workflow ([4d2f1e0](https://github.com/openCoreEMR/github-workflows-public/commit/4d2f1e0675a3d0a536e523f624b0a7df0a0b3e4d))

## [1.1.2](https://github.com/openCoreEMR/github-workflows-public/compare/1.1.1...1.1.2) (2026-10-22)


### Bug Fixes

* do not leave checkout token in actionlint and hadolint ([ce00a3b](https://github.com/openCoreEMR/github-workflows-public/commit/ce00a3ba4185fc07d11609e5b5705f8d5fcb2662))
* install pinned linter binaries to avoid Docker Hub 429s ([d933c9b](https://github.com/openCoreEMR/github-workflows-public/commit/d933c9b331d0c8d45793bc0dcd9939e43abe540c))
* stop shared workflows from pulling Docker Hub images anonymously ([fb5b2d9](https://github.com/openCoreEMR/github-workflows-public/commit/fb5b2d974725f36cfd87a6f93dc57aa2084c3669))

## [1.1.1](https://github.com/openCoreEMR/github-workflows-public/compare/1.1.0...1.1.1) (2026-10-20)


### Bug Fixes

* accept the concurrency queue key in the shared actionlint check ([3036a0f](https://github.com/openCoreEMR/github-workflows-public/commit/3036a0f282fb7425f2eaac671f7d0ecc65e94a2a))
* accept the concurrency queue key in the shared actionlint check ([bf7b976](https://github.com/openCoreEMR/github-workflows-public/commit/bf7b976e3857305db34a6422e8ee8c9a0a3296ce))
* **release-please:** bump action to v5.0.0-oce.4 ([04d2a7d](https://github.com/openCoreEMR/github-workflows-public/commit/04d2a7dd3709fe122dbd93c077e5cfd8a098a63e))

## [1.1.0](https://github.com/openCoreEMR/github-workflows-public/compare/1.0.2...1.1.0) (2026-09-25)


### Features

* expose per-component release outputs ([#33](https://github.com/openCoreEMR/github-workflows-public/issues/33)) ([92128ff](https://github.com/openCoreEMR/github-workflows-public/commit/92128ffa4e2e5976fb541df18899f667bc625252))

## [1.0.2](https://github.com/openCoreEMR/github-workflows-public/compare/1.0.1...1.0.2) (2026-09-02)


### Miscellaneous Chores

* cut 1.0.2 to ship release-please-action v5.0.0-oce.3 ([b814b42](https://github.com/openCoreEMR/github-workflows-public/commit/b814b4258a11e3b08ef02f2f8ba8ff9d7ae9bc51))

## [1.0.1](https://github.com/openCoreEMR/github-workflows-public/compare/1.0.0...1.0.1) (2026-09-02)


### Bug Fixes

* **release-please:** bump action to v5.0.0-oce.2 (uv.lock support) ([#23](https://github.com/openCoreEMR/github-workflows-public/issues/23)) ([caf5a3a](https://github.com/openCoreEMR/github-workflows-public/commit/caf5a3a86fc69091dc5db9ef2ff4b2c1e06514b8))
* run actionlint from the OCE fork with corrected action metadata ([ef92691](https://github.com/openCoreEMR/github-workflows-public/commit/ef92691761a24ef54c5b403b755a9a3b5bdd9dcc))
* use the canonical client-id input for create-github-app-token ([14814a3](https://github.com/openCoreEMR/github-workflows-public/commit/14814a3857289872966204ac8e43bec1c09fc873))


### Documentation

* **release-please:** annotated tags are the default ([#25](https://github.com/openCoreEMR/github-workflows-public/issues/25)) ([7353655](https://github.com/openCoreEMR/github-workflows-public/commit/73536556a6627577d01df41147a17447e2ff9101))

## [1.0.0](https://github.com/openCoreEMR/github-workflows-public/compare/0.0.6...1.0.0) (2026-05-20)


### Features

* **release-please:** read org credentials so `secrets: inherit` works ([#16](https://github.com/openCoreEMR/github-workflows-public/issues/16)) ([de96c43](https://github.com/openCoreEMR/github-workflows-public/commit/de96c43ed98713e3b69ef309c71527000f36d277))


### Miscellaneous Chores

* release 1.0.0 ([09c04b9](https://github.com/openCoreEMR/github-workflows-public/commit/09c04b96bebf2d023f5a77badb844216bf0aeab0))

## [0.0.6](https://github.com/openCoreEMR/github-workflows-public/compare/0.0.5...0.0.6) (2026-05-15)


### Features

* **release-please:** accept App credentials and mint token in-job ([#13](https://github.com/openCoreEMR/github-workflows-public/issues/13)) ([8c08ff2](https://github.com/openCoreEMR/github-workflows-public/commit/8c08ff234e87f1e95a53b8da241cff1379c4220d))

## [0.0.5](https://github.com/openCoreEMR/github-workflows-public/compare/0.0.4...0.0.5) (2026-05-14)


### Documentation

* **workflows:** document required caller permissions to prevent startup_failure ([#10](https://github.com/openCoreEMR/github-workflows-public/issues/10)) ([60d551d](https://github.com/openCoreEMR/github-workflows-public/commit/60d551dfc89158af9d0491087393d76a887bea55))

## [0.0.4](https://github.com/openCoreEMR/github-workflows-public/compare/0.0.3...0.0.4) (2026-05-12)


### Bug Fixes

* **php-tests:** make coverage opt-in; install pcov by default ([#8](https://github.com/openCoreEMR/github-workflows-public/issues/8)) ([1c845d1](https://github.com/openCoreEMR/github-workflows-public/commit/1c845d1328d41d8f1de513f028f26be84198d232))

## [0.0.3](https://github.com/openCoreEMR/github-workflows-public/compare/0.0.2...0.0.3) (2026-05-12)


### Documentation

* document recommended caller paths filter for each reusable ([#5](https://github.com/openCoreEMR/github-workflows-public/issues/5)) ([d363ec6](https://github.com/openCoreEMR/github-workflows-public/commit/d363ec6332efddf6d6f3d57121d75b6932530c37))
* refine recommended paths defaults ([#7](https://github.com/openCoreEMR/github-workflows-public/issues/7)) ([3a560b3](https://github.com/openCoreEMR/github-workflows-public/commit/3a560b33ff836a1bf42641f63f0b99699a608947))

## [0.0.2](https://github.com/openCoreEMR/github-workflows-public/compare/0.0.1...0.0.2) (2026-05-08)


### Features

* add reusable PHP CI workflows ([#3](https://github.com/openCoreEMR/github-workflows-public/issues/3)) ([ada5bea](https://github.com/openCoreEMR/github-workflows-public/commit/ada5beafeb009073f3c61663d012334a6d9f62c4))

## [0.0.1](https://github.com/openCoreEMR/github-workflows-public/compare/0.0.0...0.0.1) (2026-05-07)


### Features

* add reusable release-please workflow ([#1](https://github.com/openCoreEMR/github-workflows-public/issues/1)) ([19e60d8](https://github.com/openCoreEMR/github-workflows-public/commit/19e60d815c480e2f653a073c8a269f1a5f5ae035))

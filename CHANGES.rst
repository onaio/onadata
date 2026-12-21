Changelog for Onadata
=====================

``* represents releases that introduce new migrations``

v5.31.10(2026-12-21)*
---------------------
- feat: compress CSV form media downloads
  [@ukanga]
  `PR #3379 https://github.com/onaio/onadata/pull/3379`
- fix: patch OpenSSL and update Python dependencies, including Django 5.2.19 and 5.2.20 security fixes
  [@ukanga]
  `PR #3381 https://github.com/onaio/onadata/pull/3381`
- fix: submissions no longer update soft-deleted entities
  [@kelvin-muchiri]
  `PR #3383 https://github.com/onaio/onadata/pull/3383`
- fix: serve static files with their content type from the Docker image
  [@kelvin-muchiri]
  `PR #3388 https://github.com/onaio/onadata/pull/3388`
- fix: run SessionMiddleware before CommonMiddleware
  [@FrankApiyo]
  `PR #3326 https://github.com/onaio/onadata/pull/3326`
- fix: re-saving a submission no longer re-applies its entity update
  [@kelvin-muchiri]
  `PR #3371 https://github.com/onaio/onadata/pull/3371`
- test: stop three API tests failing at random
  [@kelvin-muchiri]
  `PR #3389 https://github.com/onaio/onadata/pull/3389`
- fix: leave form definitions out when listing a form's exports
  [@kelvin-muchiri]
  `PR #3386 https://github.com/onaio/onadata/pull/3386`
- perf: add a composite index for messaging
  [@ukanga]
  `PR #3392 https://github.com/onaio/onadata/pull/3392`
- fix: editing a submission leaves entities it already updated unchanged
  [@kelvin-muchiri]
  `PR #3393 https://github.com/onaio/onadata/pull/3393`
- fix: a blank field in an entity update submission clears the property
  [@kelvin-muchiri]
  `PR #3382 https://github.com/onaio/onadata/pull/3382`
- fix: reject malformed entity IDs in submissions
  [@ukanga]
  `PR #3395 https://github.com/onaio/onadata/pull/3395`
- fix: refuse expired and malformed step-up grants
  [@FrankApiyo]
  `PR #3409 https://github.com/onaio/onadata/pull/3409`
- ci: enforce commit message standards
  [@ukanga]
  `PR #3413 https://github.com/onaio/onadata/pull/3413`

v5.31.9(2026-12-01)
--------------------
- fix: keep audit logs sent with submissions
  [@kelvin-muchiri]
  `PR #3362 https://github.com/onaio/onadata/pull/3362`
- ci: free runner disk space before the Trivy scan
  [@kelvin-muchiri]
  `PR #3365 https://github.com/onaio/onadata/pull/3365`

v5.31.8(2026-11-30)
--------------------
- feat: add opt-in pagination without counts
  [@ukanga]
  `PR #3359 https://github.com/onaio/onadata/pull/3359`
- fix: pin patched ODK Validate in Docker images
  [@ukanga]
  `PR #3358 https://github.com/onaio/onadata/pull/3358`

v5.31.7(2026-11-26)
--------------------
- fix: keep form manifest working when a media link has no file extension
  [@kelvin-muchiri]
  `PR #3351 https://github.com/onaio/onadata/pull/3351`
- fix: list uploaded media files with spaces in their names under their own name
  [@kelvin-muchiri]
  `PR #3354 https://github.com/onaio/onadata/pull/3354`
- fix: remove the unreachable Briefcase media download
  [@kelvin-muchiri]
  `PR #3353 https://github.com/onaio/onadata/pull/3353`
- chore: update ona-oidc to 2.12.0
  [@FrankApiyo]
  `PR #3355 https://github.com/onaio/onadata/pull/3355`

v5.31.6(2026-11-24)
--------------------
- fix: skip lockout email for accounts without an email address
  [@cpruijsen]
  `PR #3283 https://github.com/onaio/onadata/pull/3283`
- fix: use GeoJsonSerializer when geojson is requested via the format query param
  [@SAY-5]
  `PR #3124 https://github.com/onaio/onadata/pull/3124`
- fix: send lockout emails at most once a day per account
  [@FrankApiyo]
  `PR #3324 https://github.com/onaio/onadata/pull/3324`
- fix: mark decryption failed when submission is not valid UTF-8
  [@kelvin-muchiri]
  `PR #3327 https://github.com/onaio/onadata/pull/3327`
- fix: cache form lists and manifests per request host
  [@FrankApiyo]
  `PR #3333 https://github.com/onaio/onadata/pull/3333`
- feat: add MQTT topic mappings for export events
  [@ukanga]
  `PR #3338 https://github.com/onaio/onadata/pull/3338`
- fix: resolve open dependency and workflow security alerts
  [@kelvin-muchiri]
  `PR #3343 https://github.com/onaio/onadata/pull/3343`
- ci: apply VEX advisories in Trivy scans and cache them between runs
  [@kelvin-muchiri]
  `PR #3344 https://github.com/onaio/onadata/pull/3344`
- fix: keep form counters when saving an out-of-date form copy
  [@kelvin-muchiri]
  `PR #3332 https://github.com/onaio/onadata/pull/3332`
- chore: update ona-oidc to v2.11.0
  [@FrankApiyo]
  `PR #3342 https://github.com/onaio/onadata/pull/3342`

v5.31.5(2026-11-11)
--------------------
- fix: recount submissions on the primary database
  [@FrankApiyo]
  `PR #3316 https://github.com/onaio/onadata/pull/3316`
- test: compare merged dataset source forms regardless of order
  [@FrankApiyo]
  `PR #3317 https://github.com/onaio/onadata/pull/3317`
- fix: support OpenID Connect prompt=none
  [@kahummer]
  `PR #3319 https://github.com/onaio/onadata/pull/3319`

v5.31.4(2026-11-04)
--------------------
- perf: annotate merged dataset submissions after permission filtering
  [@FrankApiyo]
  `PR #3300 https://github.com/onaio/onadata/pull/3300`
- perf: avoid per-form queries when listing and retrieving merged datasets
  [@FrankApiyo]
  `PR #3301 https://github.com/onaio/onadata/pull/3301`
- fix: exclude deleted parent forms from merged dataset totals and report zero
  [@FrankApiyo]
  `PR #3302 https://github.com/onaio/onadata/pull/3302`
- fix: order merged dataset list so pagination is stable
  [@FrankApiyo]
  `PR #3304 https://github.com/onaio/onadata/pull/3304`
- perf: scope merged dataset permission check to the requested dataset
  [@FrankApiyo]
  `PR #3303 https://github.com/onaio/onadata/pull/3303`
- fix: exclude deleted source forms from merged dataset reads
  [@FrankApiyo]
  `PR #3305 https://github.com/onaio/onadata/pull/3305`
- perf: cache a submission count of zero for forms
  [@FrankApiyo]
  `PR #3311 https://github.com/onaio/onadata/pull/3311`
- perf: batch v2 project list permission, star and cache lookups
  [@FrankApiyo]
  `PR #3309 https://github.com/onaio/onadata/pull/3309`
- fix: order form and dataview lists so pagination is stable
  [@FrankApiyo]
  `PR #3306 https://github.com/onaio/onadata/pull/3306`
- perf: annotate v2 project last submission date after permission filtering
  [@FrankApiyo]
  `PR #3307 https://github.com/onaio/onadata/pull/3307`
- perf: defer form definitions on merged dataset list and retrieve
  [@FrankApiyo]
  `PR #3279 https://github.com/onaio/onadata/pull/3279`
- perf: avoid per-form queries when listing forms
  [@FrankApiyo]
  `PR #3310 https://github.com/onaio/onadata/pull/3310`
- fix: clear the cached profile after a metadata-only update
  [@kelvin-muchiri]
  `PR #3312 https://github.com/onaio/onadata/pull/3312`
- fix: require form access to read submission reviews
  [@kelvin-muchiri]
  `Commit 2bbe395f6 https://github.com/onaio/onadata/commit/2bbe395f6fe7a0fcc49261247f4dd642ddda6b63`
- fix: make organization members GET read-only
  [@kelvin-muchiri]
  `Commit 49fc6a5ba https://github.com/onaio/onadata/commit/49fc6a5bade651e1a910dc50e4e6c494dc6226a0`
- fix: reject invitation actions for another project's invitation
  [@kelvin-muchiri]
  `Commit 6f0548297 https://github.com/onaio/onadata/commit/6f0548297aeda0602af518f97018d7ec696bb692`
- fix: require delete permission to delete an organization
  [@kelvin-muchiri]
  `Commit 5aa13648f https://github.com/onaio/onadata/commit/5aa13648f89e9c5b3fcfec88c9c3b3fa2ef63343`
- fix: reject key rotation for another organization's key
  [@kelvin-muchiri]
  `Commit 16c8bfaa2 https://github.com/onaio/onadata/commit/16c8bfaa2f4bd1ebc5738ab4069b8ea7fb20edbc`
- fix: require project view access for star actions and starred lists
  [@kelvin-muchiri]
  `Commit 0c1a3bdf7 https://github.com/onaio/onadata/commit/0c1a3bdf7da549caa86ec14678dd28fa126b595c`
- fix: require form view access to add or move submission notes
  [@kelvin-muchiri]
  `Commit 91970bb7d https://github.com/onaio/onadata/commit/91970bb7d2649bddfcdb89f300152ba649e6890a`
- Raise dependency security minimums
  [@ukanga]
  `Commit 8217429a8 https://github.com/onaio/onadata/commit/8217429a84ee686b4f99e2b82e3ed6c99c70323b`
- fix: require data access to read submissions of public forms
  [@FrankApiyo]
  `Commit c62a382e4 https://github.com/onaio/onadata/commit/c62a382e4adbdfbf47878340f052fe74889c0da7`
- fix: clear merged dataset caches when source form submissions change
  [@FrankApiyo]
  `PR #3313 https://github.com/onaio/onadata/pull/3313`

v5.31.3(2026-10-26)*
--------------------
- feat: name the linked dataset when access to it is denied
  [@kelvin-muchiri]
  `PR #3286 https://github.com/onaio/onadata/pull/3286`
- fix: decrypt a submission once however many decryption tasks run
  [@kelvin-muchiri]
  `PR #3289 https://github.com/onaio/onadata/pull/3289`
- Distrust compromised eMudhra CA certificates
  [@ukanga]
  `Commit f3bc10bb0 https://github.com/onaio/onadata/commit/f3bc10bb0c243f52bb00890c8971fd7f1e72bcdf`
- Authorize messaging reads and restrict event verbs
  [@ukanga]
  `Commit c4968b446 https://github.com/onaio/onadata/commit/c4968b446c80e3ccf5adcd33041d040bb3476f53`
- Reject messaging access to unavailable targets
  [@ukanga]
  `Commit e9fa0e445 https://github.com/onaio/onadata/commit/e9fa0e4453053320a6f6ed9089b059e7c7befad2`
- Make messaging API read-only
  [@ukanga]
  `Commit 590582db6 https://github.com/onaio/onadata/commit/590582db680f6973856b38bdf989e816adf4a73a`
- Add signed URLs to JSON data responses
  [@ukanga]
  `Commit c39c0d0f5 https://github.com/onaio/onadata/commit/c39c0d0f5bf6b34530b3c1ca9583ed621e60e2d8`
- chore: update dependencies for the security release
  [@FrankApiyo]
  `PR #3292 https://github.com/onaio/onadata/pull/3292`

v5.31.2(2026-10-06)
--------------------
- ci: bump postgres service image to 17
  [@FrankApiyo]
  `PR #3278 https://github.com/onaio/onadata/pull/3278`
- Security fixes: September 2026 batch
  [@kelvin-muchiri]
  `PR #3280 https://github.com/onaio/onadata/pull/3280`

v5.31.1(2026-09-30)*
--------------------
- perf: stop user creation scanning logger_instance
  [@FrankApiyo]
  `PR #3272 https://github.com/onaio/onadata/pull/3272`

v5.31.0(2026-09-30)
--------------------
- fix: show fixable vulnerabilities in Slack details
  [@ukanga]
  `PR #3262 https://github.com/onaio/onadata/pull/3262`
- feat: identify edited managed form's submission from the Enketo header
  [@kelvin-muchiri]
  `PR #3269 https://github.com/onaio/onadata/pull/3269`

v5.30.0(2026-09-17)*
--------------------
- feat: track validation status of decrypted submissions
  [@kelvin-muchiri]
  `PR #3223 https://github.com/onaio/onadata/pull/3223`
- fix: stop stale json overwriting decrypted instance data
  [@FrankApiyo]
  `PR #3258 https://github.com/onaio/onadata/pull/3258`
- fix: let Briefcase download attachments of private forms
  [@kelvin-muchiri]
  `PR #3260 https://github.com/onaio/onadata/pull/3260`

v5.29.0(2026-09-10)
--------------------
- feat(2fa): two-factor authentication
  [@FrankApiyo]
  `PR #3207 https://github.com/onaio/onadata/pull/3207`

v5.28.0(2026-09-03)
--------------------
- fix: handle expired Enketo JWTs
  [@ukanga]
  `PR #3252 https://github.com/onaio/onadata/pull/3252`
- Security Updates
  [@ukanga, @kelvin-muchiri, @FrankApiyo]

v5.27.0(2026-09-02)
--------------------
- feat: allow replacing managed encrypted forms
  [@kelvin-muchiri]
  `PR #3229 https://github.com/onaio/onadata/pull/3229`
- feat(api): include is_managed on project forms
  [@kelvin-muchiri]
  `pr #3248 https://github.com/onaio/onadata/pull/3248`
- fix: make Enketo request timeout configurable and handle request failures
  [@FrankApiyo]
  `pr #3242 https://github.com/onaio/onadata/pull/3242`
- fix(api): keep format suffix out of email usernames
  [@kelvin-muchiri]
  `pr #3245 https://github.com/onaio/onadata/pull/3245`
- fix: form uniqueness migration fails on older deployments
  [@kelvin-muchiri]
  `pr #3235 https://github.com/onaio/onadata/pull/3235`
- chore: clean up viewer_tools dead code and return annotations
  [@FrankApiyo]
  `pr #3249 https://github.com/onaio/onadata/pull/3249`

v5.26.0(2026-08-26)*
--------------------
- feat(entities): support restoring a soft-deleted EntityList
  [@kelvin-muchiri]
  `PR #3179 https://github.com/onaio/onadata/pull/3179`
- feat(entities): create/update Entities from repeats
  [@kelvin-muchiri]
  `PR #3186 https://github.com/onaio/onadata/pull/3186`
- feat(entities): create/update Entities in multiple lists
  [@kelvin-muchiri]
  `PR #3187 https://github.com/onaio/onadata/pull/3187`
- fix: preserve managed encryption status when rebuilding survey from XLSForm
  [@kelvin-muchiri]
  `PR #3191 https://github.com/onaio/onadata/pull/3191`
- Fix UserActivity creation with read replicas
  [@ukanga]
  `PR #3189 https://github.com/onaio/onadata/pull/3189`
- fix: record submitting user on decrypted attachments
  [@kelvin-muchiri]
  `PR #3194 https://github.com/onaio/onadata/pull/3194`
- fix: wrap entity mutations in a transaction
  [@kelvin-muchiri]
  `PR #3195 https://github.com/onaio/onadata/pull/3195`
- Enforce PKCE S256 for authorization code flows
  [@ukanga]
  `PR #3192 https://github.com/onaio/onadata/pull/3192`
- Sign Azure original image attachment URLs
  [@ukanga]
  `PR #3198 https://github.com/onaio/onadata/pull/3198`
- fix: coerce trigger lists to tuples when rebuilding survey from JSON
  [@kelvin-muchiri]
  `PR #3197 https://github.com/onaio/onadata/pull/3197`
- Publish security fixes
  [@ukanga]
  `PR #3203 https://github.com/onaio/onadata/pull/3203`
- Fix CSV import delimiter detection
  [@ukanga]
  `PR #3199 https://github.com/onaio/onadata/pull/3199`
- Enforce active organization visibility for projects and forms
  [@ukanga]
  `PR #3178 https://github.com/onaio/onadata/pull/3178`
- fix: preserve encrypted submission ciphertext when form encryption is off
  [@kelvin-muchiri]
  `PR #3206 https://github.com/onaio/onadata/pull/3206`
- Fix AttributeError during CSV import with legacy XLSForm JSON
  [@ukanga]
  `PR #3202 https://github.com/onaio/onadata/pull/3202`
- Fix flaky test in test_abstract_viewset.py
  [@ukanga]
  `PR #3204 https://github.com/onaio/onadata/pull/3204`
- fix: soft delete suffix handling and name reuse for EntityList and XForm
  [@kelvin-muchiri]
  `PR #3183 https://github.com/onaio/onadata/pull/3183`
- ci: run checks for security branch pull requests
  [@ukanga]
  `PR #3208 https://github.com/onaio/onadata/pull/3208`
- fix(exports): make SAV locale independent of host
  [@ukanga]
  `PR #3210 https://github.com/onaio/onadata/pull/3210`
- chore: bump pre-commit hooks for Python 3.13
  [@ukanga]
  `PR #3213 https://github.com/onaio/onadata/pull/3213`
- feat(messaging): audit log profile changes
  [@kelvin-muchiri]
  `PR #3217 https://github.com/onaio/onadata/pull/3217`
- fix(messaging): record audit events for encryption keys and entity lists
  [@kelvin-muchiri]
  `PR #3219 https://github.com/onaio/onadata/pull/3219`
- perf: add composite xform_id date indexes to Instance
  [@kelvin-muchiri]
  `PR #3209 https://github.com/onaio/onadata/pull/3209`
- feat(api): send instance_attachments with enketo edit URL requests
  [@kelvin-muchiri]
  `PR #3212 https://github.com/onaio/onadata/pull/3212`
- test: fix the ordering and encoding assumptions failing CI
  [@FrankApiyo]
  `PR #3220 https://github.com/onaio/onadata/pull/3220`
- Preserve metadata filenames in signed URLs
  [@ukanga]
  `PR #3218 https://github.com/onaio/onadata/pull/3218`
- fix: scope submission edit URLs to the submission
  [@kelvin-muchiri]
  `PR #3222 https://github.com/onaio/onadata/pull/3222`
- chore(ci): bump docker/login-action from 3.7.0 to 4.2.0
  [@dependabot[bot]]
  `PR #3147 https://github.com/onaio/onadata/pull/3147`
- chore(ci): bump actions/cache from 4.3.0 to 6.1.0
  [@dependabot[bot]]
  `PR #3150 https://github.com/onaio/onadata/pull/3150`
- chore(ci): bump actions/setup-python from 5.6.0 to 7.0.0
  [@dependabot[bot]]
  `PR #3148 https://github.com/onaio/onadata/pull/3148`
- chore(ci): bump aws-actions/configure-aws-credentials from ff717079ee2060e4bcee96c4779b553acc87447c to 7474bc4690e29a8392af63c5b98e7449536d5c3a
  [@dependabot[bot]]
  `PR #3151 https://github.com/onaio/onadata/pull/3151`
- chore(deps): update pinned dependencies
  [@kelvin-muchiri]
  `PR #3232 https://github.com/onaio/onadata/pull/3232`

v5.23.0(2026-07-20)
-------------------
- feat(entities): capture audit log on EntityList deletion
  [@kelvin-muchiri]
  `PR #3180 https://github.com/onaio/onadata/pull/3180`
- feat(messaging): group by verb, user in messaging endpoint
  [@kelvin-muchiri]
  `PR #3159 https://github.com/onaio/onadata/pull/3159`
- fix(auth): per-user PasswordHistory uniqueness (login lockout)
  [@FrankApiyo]
  `PR #3173 https://github.com/onaio/onadata/pull/3173`
- feat(v2): server-side project search, sort & role/starred/shared filters
  [@FrankApiyo]
  `PR #3172 https://github.com/onaio/onadata/pull/3172`

v5.22.3(2026-07-09)
-------------------
- fix: register XForm with django-reversion
  [@kelvin-muchiri]
  `PR #3170 https://github.com/onaio/onadata/pull/3170`

v5.22.2(2026-07-09)
-------------------
- refactor: move user activity backfill out of migrations
  [@ukanga]
  `PR #3167 https://github.com/onaio/onadata/pull/3167`

v5.22.1(2026-07-08)
-------------------
- perf(messaging): cache list endpoint responses
  [@kelvin-muchiri]
  `PR #3158 https://github.com/onaio/onadata/pull/3158`
- fix: project permission propagation to KPI
  [@kelvin-muchiri]
  `PR #3161 https://github.com/onaio/onadata/pull/3161`
- fix(kpi): resolve asset uid from source metadata when propagating permissions
  [@kelvin-muchiri]
  `PR #3164 https://github.com/onaio/onadata/pull/3164`
- fix: don't mark __enketo_meta_username cookie HttpOnly
  [@FrankApiyo]
  `PR #3165 https://github.com/onaio/onadata/pull/3165`

v5.22.0(2026-07-01)*
--------------------
- fix: don't classify version numbers in form titles as URLs
  [@kelvin-muchiri]
  `PR #3139 https://github.com/onaio/onadata/pull/3139`
- Address security update findings
  [@ukanga]
  `PR #3136 https://github.com/onaio/onadata/pull/3136`
- fix(exports): sanitize SPSS-invalid characters in SAV export variable names
  [@kelvin-muchiri]
  `PR #3146 https://github.com/onaio/onadata/pull/3146`
- chore: clean up v2 project endpoints and star/unstar handling
  [@kelvin-muchiri]
  `PR #3152 https://github.com/onaio/onadata/pull/3152`
- Add inactive account deactivation lifecycle
  [@ukanga]
  `PR #3156 https://github.com/onaio/onadata/pull/3156`

v5.21.0(2026-06-24)*
--------------------
- Add last_edited_by to submissions
  [@ukanga]
  `PR #3128 https://github.com/onaio/onadata/pull/3128`
- feat: case-insensitive partial username search on /users
  [@kelvin-muchiri]
  `PR #3133 https://github.com/onaio/onadata/pull/3133`
- fix: invalidate team-users cache when a team's project role changes
  [@FrankApiyo]
  `PR #3134 https://github.com/onaio/onadata/pull/3134`


v5.20.0(2026-06-17)
-------------------
- chore: bump cryptography, valigetta, and lxml
  [@FrankApiyo]
  `PR #3119 https://github.com/onaio/onadata/pull/3119`
- fix(security): key login lockout on canonical username
  [@kelvin-muchiri]
  `PR #3118 https://github.com/onaio/onadata/pull/3118`
- Include filenames in upload validation errors
  [@ukanga]
  `PR #3121 https://github.com/onaio/onadata/pull/3121`
- Fix public project response caching
  [@ukanga]
  `PR #3120 https://github.com/onaio/onadata/pull/3120`
- fix: rate limit password reset requests
  [@ukanga]
  `PR #3122 https://github.com/onaio/onadata/pull/3122`
- fix: save a new form version when a form is replaced
  [@kelvin-muchiri]
  `PR #3075 https://github.com/onaio/onadata/pull/3075`
- fix: case-insensitive username uniqueness + hyphenated username URL support
  [@kelvin-muchiri]
  `PR #3126 https://github.com/onaio/onadata/pull/3126`
- feat(security): rate-limit HTTP Basic and OAuth2 password-grant logins
  [@kelvin-muchiri]
  `PR #3127 https://github.com/onaio/onadata/pull/3127`
- fix: exclude inactive users from project users list
  [@kelvin-muchiri]
  `PR #3131 https://github.com/onaio/onadata/pull/3131`


v5.19.0(2026-06-04)
-------------------
- Add bbox endpoint for forms, dataviews, and merged datasets
  [@FrankApiyo]
  `PR #3072 https://github.com/onaio/onadata/pull/3072`
- Add challenge-free OIDC session endpoint for silently restoring a browser session
  [@ukanga]
  `PR #3112 https://github.com/onaio/onadata/pull/3112`
- ci: optimize Prospector static analysis workflow
  [@ukanga]
  `PR #3103 https://github.com/onaio/onadata/pull/3103`
- fix(forms): exclude inactive users from form gallery
  [@ukanga]
  `PR #3115 https://github.com/onaio/onadata/pull/3115`
- feat(security): enforce failed-login lockout on /accounts/login
  [@kelvin-muchiri]
  `PR #3116 https://github.com/onaio/onadata/pull/3116`

v5.18.0(2026-06-03)
-------------------
- feat(projects): add v2 project users endpoint
  [@kelvin-muchiri]
  `PR #3098 https://github.com/onaio/onadata/pull/3098`
- feat(projects): add v2 project teams endpoint
  [@kelvin-muchiri]
  `PR #3099 https://github.com/onaio/onadata/pull/3099`
- chore(deps-dev): bump tmp to 0.2.6
  [@ukanga]
  `PR #3101 https://github.com/onaio/onadata/pull/3101`
- fix(viewer): support uppercase export types
  [@ukanga]
  `PR #3100 https://github.com/onaio/onadata/pull/3100`
- fix(exports): convert bool values for SAV exports
  [@ukanga]
  `PR #3102 https://github.com/onaio/onadata/pull/3102`
- feat(security): enforce strict file-type validation on uploads
  [@ukanga]
  `PR #3092 https://github.com/onaio/onadata/pull/3092`

v5.17.1 (2026-05-28)
--------------------
- feat: block login to organization accounts
  [@ukanga]
  `PR #3090 https://github.com/onaio/onadata/pull/3090`
- fix(logger): force viewer.0001 before partition cutover
  [@ukanga]
  `PR #3087 https://github.com/onaio/onadata/pull/3087`
- Disable API auth challenges for OIDC endpoints
  [@ukanga]
  `PR #3094 https://github.com/onaio/onadata/pull/3094`
- fix(oidc): clear stale auth cookies on login entry
  [@FrankApiyo]
  `PR #3096 https://github.com/onaio/onadata/pull/3096`

v5.17.0 (2026-05-20)
--------------------
- Bump ona-oidc version to v2.9.0
  [@FrankApiyo]
  `PR #3088 https://github.com/onaio/onadata/pull/3088`

v5.16.0 (2026-05-18)
--------------------
- Make django.contrib.admin optional
  [@ukanga]
  `PR #3070 https://github.com/onaio/onadata/pull/3070`
- fix(security): set Secure flag on session/CSRF/Enketo cookies
  [@ukanga]
  `PR #3078 https://github.com/onaio/onadata/pull/3078`
- fix: guard user reset against primitive JSON bodies
  [@ukanga]
  `PR #3080 https://github.com/onaio/onadata/pull/3080`

v5.15.3 (2026-04-22)
--------------------
- fix: disable Google OAuth PKCE code verifier auto-generation
  [@kelvin-muchiri]
  `PR #3067 https://github.com/onaio/onadata/pull/3067`

v5.15.2 (2026-04-16)
--------------------
- fix: stale CSV exports after Entity soft delete
  [@kelvin-muchiri]
  `PR #3054 https://github.com/onaio/onadata/pull/3054`
- fix: handle pylibmc.TooBig in cache operations
  [@ukanga]
  `PR #3063 https://github.com/onaio/onadata/pull/3063`

v5.15.1 (2026-04-10)
--------------------
- chore(deps): regenerate requirements with Python 3.13 and django 5.2.13
  [@ukanga]
  `PR #3055 https://github.com/onaio/onadata/pull/3055`
- fix: set explicit fileLabel for SavWriter to avoid getpass.getuser() call
  [@FrankApiyo]
  `PR #3053 https://github.com/onaio/onadata/pull/3053`
- fix: stale project caches after sharing project w/ team
  [@kelvin-muchiri]
  `PR #3052 https://github.com/onaio/onadata/pull/3052`
- Project reversion api tracking
  [@ukanga]
  `PR #3051 https://github.com/onaio/onadata/pull/3051`


v5.15.0 (2026-03-19)
--------------------
- Switch to Python 3.13 from 3.10.19
  [@ukanga]
  `PR #3013 https://github.com/onaio/onadata/pull/3013`
- feat: edit decrypted submission
  [@kelvin-muchiri]
  `PR #3009 https://github.com/onaio/onadata/pull/3009`
- Update dependencies
  [@FrankApiyo]
  `PR #3015 https://github.com/onaio/onadata/pull/3015`
- fix: upgrade trivy-action to v0.34.0 (CWE-78)
  [@ukanga]
  `PR #3020 https://github.com/onaio/onadata/pull/3020`
- fix: incorrect cors middlware placement
  [@kelvin-muchiri]
  `PR #3021 https://github.com/onaio/onadata/pull/3021`
- Fix missing dependency and layer compression issue
  [@FrankApiyo]
  `PR #3022 https://github.com/onaio/onadata/pull/3022`
- fix: make user registration atomic to prevent inactive user state
  [@kelvin-muchiri]
  `PR #3018 https://github.com/onaio/onadata/pull/3018`
- fix: target base stage and preserve venv in docker-compose
  [@kelvin-muchiri]
  `PR #3023 https://github.com/onaio/onadata/pull/3023`
- fix: sanitize CSV/XLSX exports to prevent formula injection (CWE-1236)
  [@FrankApiyo]
  `PR #3024 https://github.com/onaio/onadata/pull/3024`
- fix: entity rejected if duplicate in other project
  [@kelvin-muchiri]
  `PR #3026 https://github.com/onaio/onadata/pull/3026`
- fix: entity update fails if duplicate uuid exists in another project
  [@kelvin-muchiri]
  `PR #3027 https://github.com/onaio/onadata/pull/3027`
- fix: handle pyxform Itemset objects in SAV export value labels
  [@FrankApiyo]
  `PR #3029 https://github.com/onaio/onadata/pull/3029`
- fix: ModuleNotFoundError: No module named 'pkg_resources
  [@kelvin-muchiri]
  `PR #3011 https://github.com/onaio/onadata/pull/3011`
- chore: update requirements
  [@ukanga]
  `PR #3032 https://github.com/onaio/onadata/pull/3032`
- Fix/trivy supply chain remediation v2
  [@ukanga]
  `PR #3036 https://github.com/onaio/onadata/pull/3036`
- fix: pin trivy-action and setup-trivy to commit SHAs
  [@FrankApiyo]
  `PR #3035 https://github.com/onaio/onadata/pull/3035`
- fix: remove hardcoded ioLocale from SavWriter to fix locale error
  [@FrankApiyo]
  `PR #3034 https://github.com/onaio/onadata/pull/3034`
- feat: persist enketo URLs in MetaData and improve error handling
  [@FrankApiyo]
  `PR #3031 https://github.com/onaio/onadata/pull/3031`
- fix: make find_choice_label defensive against non-dict choices
  [@FrankApiyo]
  `PR #3047 https://github.com/onaio/onadata/pull/3047`
- fix: decrypting Instance fails if form inactive
  [@kelvin-muchiri]
  `PR #3048 https://github.com/onaio/onadata/pull/3048`
- fix: overriding public key allowed for managed forms
  [@kelvin-muchiri]
  `PR #3049 https://github.com/onaio/onadata/pull/3049`

v5.14.2 (2026-02-05)
--------------------
- fix: user removal from an org doesn't revoke project permissions
  [@kelvin-muchiri]
  `PR #3004 https://github.com/onaio/onadata/pull/3004`
- perf: prioritize xform.is_managed over xform.kms_keys.exists()
  [@kelvin-muchiri]
  `PR #3007 https://github.com/onaio/onadata/pull/3007`

v5.14.1 (2026-01-26)
--------------------
- Dockerfile clean-up
  [@FrankApiyo]
  `PR #3003 https://github.com/onaio/onadata/pull/3003`

v5.14.0 (2026-01-22)
--------------------
- Allow usernames to have any unicode characters
  [@FrankApiyo]
  `PR #3001 https://github.com/onaio/onadata/pull/3001`
- Update requirements to latest versions
  [@ukanga]
  `PR #2995 https://github.com/onaio/onadata/pull/2995`

v5.13.2 (2026-01-16)
--------------------
- Catch keyerror in async workers
  [@FrankApiyo]
  `PR #2997 https://github.com/onaio/onadata/pull/2997`
- Fix submit xls bug
  [@FrankApiyo]
  `PR #2998 https://github.com/onaio/onadata/pull/2998`

v5.13.1 (2026-01-14)
--------------------
- Fix: Handle trigger format backward compatibility for pyxform 4.1.0
  [@ukanga]
  `PR #2993 https://github.com/onaio/onadata/pull/2993`

v5.13.0 (2026-01-12)
--------------------
- Update to pyxform==4.1.0
  [@ukanga]
  `PR #2961 https://github.com/onaio/onadata/pull/2961`
- feat: add v2 project list endpoint
  [@kelvin-muchiri]
  `PR #2877 https://github.com/onaio/onadata/pull/2877`
- chore(deps): security updates
  [@kelvin-muchiri]
  `PR #2981 https://github.com/onaio/onadata/pull/2981`
- fix: decryption fails for data collected before encryption was disabled
  [@kelvin-muchiri]
  `PR #2983 https://github.com/onaio/onadata/pull/2983`
- fix: new Instance created if there is a edit conflict
  [@kelvin-muchiri]
  `PR #2984 https://github.com/onaio/onadata/pull/2984`
- Fix: Strip format suffixes from hyperlinked username fields
  [@FrankApiyo]
  `PR #2987 https://github.com/onaio/onadata/pull/2987`
- Fix flaky tests
  [@FrankApiyo]
  `PR #2988 https://github.com/onaio/onadata/pull/2988`


v5.12.0 (2025-12-16)
--------------------
- Revert activity log folding implementation
  [@FrankApiyo]
  `PR #2976 https://github.com/onaio/onadata/pull/2976`
- fix: delayed media submission causes decryption failure
  [@kelvin-muchiri]
  `PR #2979 https://github.com/onaio/onadata/pull/2979`

v5.11.1 (2025-12-10)
--------------------
- fix: Ensure that actstream messages are folded correctly
  [@FrankApiyo]
  `PR #2973 https://github.com/onaio/onadata/pull/2973`

v5.11.0 (2025-12-08)
--------------------
- Handle failures during partitioning cutover
  [@ukanga]
  `PR #2962 https://github.com/onaio/onadata/pull/2962`
- fix: add validation to prevent replacing encrypted forms
  [@kelvin-muchiri]
  `PR #2953 https://github.com/onaio/onadata/pull/2953`
- Fix bug in get_xform_users_with_perms fn
  [@FrankApiyo]
  `PR #2950 https://github.com/onaio/onadata/pull/2950`
- feat: support select from dataset within group in follow up form
  [@kelvin-muchiri]
  `PR #2963 https://github.com/onaio/onadata/pull/2963`
- Use PostgreSQL 15 in tests
  [@ukanga]
  `PR #2964 https://github.com/onaio/onadata/pull/2964`
- feat: create EntityList export after linking follow up form
  [@kelvin-muchiri]
  `PR #2965 https://github.com/onaio/onadata/pull/2965`
- For GeoJSON endpoint ensure all relevant fields are requested
  [@ukanga]
  `PR #2968 https://github.com/onaio/onadata/pull/2968`
- Optimize merged dataset queries
  [@FrankApiyo]
  `PR #2967 https://github.com/onaio/onadata/pull/2967`
- Add message folding for Actstream messages
  [@FrankApiyo]
  `PR #2956 https://github.com/onaio/onadata/pull/2956`

v5.10.0 (2025-11-24)*
--------------------
- dependency: Django 5.2.8
  [@ukanga]
  `PR #2955 https://github.com/onaio/onadata/pull/2955`
- feat: Add submission table partitioning
  [@ukanga]
  `PR #2952 https://github.com/onaio/onadata/pull/2952`

v5.9.0 (2025-11-18)
-------------------
- fix: export download fails if filename contains non-ascii
  [@kelvin-muchiri]
  `PR #2938 https://github.com/onaio/onadata/pull/2938`
- Add actstream message when an export is created
  [@FrankApiyo]
  `PR #2934 https://github.com/onaio/onadata/pull/2934`
- docs: add set up guide for local development
  [@kelvin-muchiri]
  `PR #2939 https://github.com/onaio/onadata/pull/2939`
- Update to python-deps:3.10.19-20251025
  [@ukanga]
  `PR #2936 https://github.com/onaio/onadata/pull/2936`
- refactor: use values_list to get single field
  [@kelvin-muchiri]
  `PR #2943 https://github.com/onaio/onadata/pull/2943`
- fix: column X does not exist when running migration
  [@kelvin-muchiri]
  `PR #2944 https://github.com/onaio/onadata/pull/2944`
- Update to Django 5.1.14
  [@ukanga]
  `PR #2946 https://github.com/onaio/onadata/pull/2946`
- Block /users/<username> & /profiles/<username> for anonymous
  [@FrankApiyo]
  `PR #2948 https://github.com/onaio/onadata/pull/2948`
- feat: import entities via CSV
  [@kelvin-muchiri]
  `PR #2928 https://github.com/onaio/onadata/pull/2928`
- feat: API endpoint to add EntityList properties
  [@kelvin-muchiri]
  `PR #2945 https://github.com/onaio/onadata/pull/2945`

v5.8.0 (2025-10-16)
------------------
- fix: Ensure decryption error metadata is not lost if Instance re-saved
  [@kelvin-muchiri]
  `PR #2920 https://github.com/onaio/onadata/pull/2920`
- perf: Improve export outdated check performance
  [@kelvin-muchiri]
  `PR #2926 https://github.com/onaio/onadata/pull/2926`
- Improve JSON submission docs
  [@ukanga]
  `PR #2929 https://github.com/onaio/onadata/pull/2929`
- Security updates
  [@ukanga]
  `PR #2930 https://github.com/onaio/onadata/pull/2930`
- Expose system errors to Sentry when uploading a form
  [@FrankApiyo]
  `PR #2935 https://github.com/onaio/onadata/pull/2935`
- Bump ona-oidc version to v2.5.1
  [@FrankApiyo]
  `PR #2935 https://github.com/onaio/onadata/pull/2935`

v5.7.0 (2025-10-07)
------------------
- Bug fix: Only send password reset emails to non-organizations
  [@FrankApiyo]
  `PR #2914 https://github.com/onaio/onadata/pull/2914`
- Add a management command to export inactive users
  [@ukanga]
  `PR #2913 https://github.com/onaio/onadata/pull/2913`
- fix: submission using project pk uses creator's `require auth` status
  [@kelvin-muchiri]
  `PR #2917 https://github.com/onaio/onadata/pull/2917`

v5.6.0(2025-09-19)
------------------

- feat: bump oidc to add ability to import user
  [@kelvin-muchiri]
  `PR #2911 https://github.com/onaio/onadata/pull/2911`

v5.5.0 (2025-09-15)
------------------
- fix: bump valigetta to v0.2.1 to resolve uncaught incorrect padding error
  [@kelvin-muchiri]
  `PR #2907 https://github.com/onaio/onadata/pull/2907`
- perf: rename default decryption status migration
  [@kelvin-muchiri]
  `PR #2908 https://github.com/onaio/onadata/pull/2908`
- feat: bump oidc to add support for auth code + PKCE
  [@kelvin-muchiri]
  `PR #2909 https://github.com/onaio/onadata/pull/2909`

v5.4.0 (2025-09-01)
------------------
- feat: track mutation type when creating/updating Entity
  [@kelvin-muchiri]
  `PR #2901 https://github.com/onaio/onadata/pull/2901`
- Fix form replacement error
  `PR #2902 https://github.com/onaio/onadata/pull/2902`
  [@FrankApiyo]

v5.3.2 (2025-08-25)
------------------
- fix: resolve mismatch between tableau schema and data if repeat section is within group section
  [@kelvin-muchiri]
  `PR #2894 https://github.com/onaio/onadata/pull/2894`
- Bump ona-oidc to v2.2.0
  `PR #2896 https://github.com/onaio/onadata/pull/2896`
  [@FrankApiyo]
- feat: prioritise regenerating XForm schema to fix broken schema after PyXForm upgrade
  `PR #2897 https://github.com/onaio/onadata/pull/2897`
  [@kelvin-muchiri]
- perf: Improve performance for migration
  `PR #2898 https://github.com/onaio/onadata/pull/2898`
  [@kelvin-muchiri]
- Update onadata base image version
  `PR #2899 https://github.com/onaio/onadata/pull/2899`
  [@FrankApiyo]

v5.3.1 (2025-08-19)
------------------
- Update Dockerfile
  `PR #2891 <https://github.com/onaio/onadata/pull/2891>`
  [@FrankApiyo]

v5.3.0 (2025-08-19)*
------------------
- Resolve corrupted submission decryption failure reason and status not saved
  `PR #2883 <https://github.com/onaio/onadata/pull/2883>`
  [@kelvin-muchiri]
- Rename Instance decryption_status plaintext to unmanaged
  `PR #2886 <https://github.com/onaio/onadata/pull/2886>`
  [@kelvin-muchiri]
- fix (xform): Update XForm schema after PyXForm upgrade
  `PR #2888 <https://github.com/onaio/onadata/pull/2888>`
  [@kelvin-muchiri]
- Add background-audio media type support
  `PR #2887 <https://github.com/onaio/onadata/pull/2887>`
  [@FrankApiyo]

v5.2.5(2025-08-06)
------------------
- Fix bug where encrypted XLSForm with choice filter has invalid XML
  `PR #2881 <https://github.com/onaio/onadata/pull/2881>`
  [@kelvin-muchiri]
- Make duplicate submission check efficient
  `PR #2879 <https://github.com/onaio/onadata/pull/2879>`
  [@kelvin-muchiri]

v5.2.4(2025-07-31)
------------------
- Skip Instance decryption if encryption is not using managed keys
- Fix slow response times on ``/api/v1/data endpoint`` due to enforcement of ``view_xform_data`` permission
  `PR #2874 <https://github.com/onaio/onadata/pull/2878>`
  [@kelvin-muchiri, @FrankApiyo]

v5.2.3(2025-07-28)
------------------
- Use safe cache operations
  `PR #2874 <https://github.com/onaio/onadata/pull/2874>`
  [@kelvin-muchiri]

v5.2.2(2025-07-23)
------------------
- Update Ona-OIDC
  `PR #2872 <https://github.com/onaio/onadata/pull/2872>`
  [@FrankApiyo]

v5.2.1(2025-07-22)
------------------
- Create index concurrently
  `PR #2870 <https://github.com/onaio/onadata/pull/2870>`
  [@kelvin-muchiri]
- Reduce final Docker image size
  `PR #2867 <https://github.com/onaio/onadata/pull/2867>`
  [@kelvin-muchiri]

v5.2.0 (2025-07-22)*
-------------------
- feature: Save submission decryption error
  `PR #2859 <https://github.com/onaio/onadata/pull/2859>`
  [@kelvin-muchiri]
- Fix submission marked as duplicate if IntegrityError is thrown
  `PR #2860 https://github.com/onaio/onadata/pull/2860`
  [@kelvin-muchiri]
- Fix media signed url missing content type header
 `PR #2862 https://github.com/onaio/onadata/pull/2862`
  [@kelvin-muchiri]
- Handle None bind attributes in ExportBuilder survey processing
  `PR #2864 https://github.com/onaio/onadata/pull/2864`
  [@FrankApiyo]
- Remove CSV export headers register
  `PR #2863 https://github.com/onaio/onadata/pull/2863`
  [@kelvin-muchiri]
- fix: Ensure organization serializer in settings is applied for organization admins
  `PR #2865 <https://github.com/onaio/onadata/pull/2865>`
  [@FrankApiyo]
- Add xform meta perms migration
  `PR #2866 <https://github.com/onaio/onadata/pull/2866>`
  [@FrankApiyo]
- Security updates
  `PR #2869 <https://github.com/onaio/onadata/pull/2869>`
  [@FrankApiyo]

v5.1.0 (2025-07-09)*
-------------------
- Decryption of submission via managed keys
 `PR #2839 <https://github.com/onaio/onadata/pull/2789>`
  [@kelvin-muchiri, @FrankApiyo]

v5.0.5 (2025-07-08)
-------------------
- Refactor: Add module for entities utility functions
  `PR #2839 <https://github.com/onaio/onadata/pull/2839>`
  [@kelvin-muchiri]
- Fix inconsistent XForm num_of_submissions
  `PR #2848 <https://github.com/onaio/onadata/pull/2848>`
  [@kelvin-muchiri]
- Fix cache poisoning vulnerability in UserProfileViewSet
  `PR #2852 <https://github.com/onaio/onadata/pull/2852>`
  [@FrankApiyo]
- chore: Update trivy image ref
  `PR #2816 <https://github.com/onaio/onadata/pull/2816>`
  [@FrankApiyo]

v5.0.4 (2025-05-19)
-------------------
- PyXForm question may have choices as None
  `PR #2798 <https://github.com/onaio/onadata/pull/2798>`
  [@ukanga]
- feat(perf): Check submission duplicate using only instanceID uuid
  `PR #2806 <https://github.com/onaio/onadata/pull/2806>`
  [@FrankApiyo]
- Optimize export register reconstruction
  `PR #2790 <https://github.com/onaio/onadata/pull/2790>`
  [@kelvin-muchiri]
- fix: Use is_active and not active when querying User model
  `PR #2809 <https://github.com/onaio/onadata/pull/2809>`
  [@FrankApiyo]
- Fix 404 eror on project submission endpoint
  `PR #2824 <https://github.com/onaio/onadata/pull/2824>`
  [@FrankApiyo]
- Resolve select one questions within repeat sections split in CSV export
  `PR #2826 <https://github.com/onaio/onadata/pull/2826>`
  [@kelvin-muchiri, @ukanga]
- Update to python 3.10.17
  `PR #2829 <https://github.com/onaio/onadata/pull/2829>`
  [@ukanga]


v5.0.3 (2025-04-15)
-------------------
- fix: Ensure survey element has the "instance" attribute
  `PR #2796 <https://github.com/onaio/onadata/pull/2796>`
  [@ukanga]

v5.0.2 (2025-04-09)
-------------------
- Update ona-oidc to v2.0.1
  `PR #2794 <https://github.com/onaio/onadata/pull/2794>`
  [@ukanga]

v5.0.1 (2025-04-09)
-------------------
- Pin Django version to < 5.2
  `PR #2777 <https://github.com/onaio/onadata/pull/2793>`
  [@ukanga]

v5.0.0 (2025-04-08)
-------------------
- Django upgrade to version 5.x.x *
  `PR #2777 <https://github.com/onaio/onadata/pull/2777>`
  [@ukanga]

v4.14.0(2025-03-26)
-------------------
- Fix new columns not showing in CSV after replacing form
  `PR #2779 <https://github.com/onaio/onadata/pull/2779>`
  [@kelvin-muchiri]
- Add a new mgt command that applies entitylist perms
  `PR #2785 <https://github.com/onaio/onadata/pull/2785>`
  [@FrankApiyo]

v4.13.0(2025-02-25)
-------------------
- Fix  Package 'openjdk-11-jre-headless' has no installation candidate
  `PR #2776 <https://github.com/onaio/onadata/pull/2776>`
  [@kelvin-muchiri]
- Ensure only authenticated users can list users
  `PR #2778 <https://github.com/onaio/onadata/pull/2778>`
  [@FrankApiyo]
- Fix form permissions not updated when project is transferred
  `PR #2775 <https://github.com/onaio/onadata/pull/2775>`
  [@kelvin-muchiri]
- Security Updates
  `PR #2773 <https://github.com/onaio/onadata/pull/2773>`
  [@kelvin-muchiri]
- Add debian bookworm unstable to include newer glibc
  `PR #2781 <https://github.com/onaio/onadata/pull/2781>`
  [@ukanga]

v4.12.0(2025-01-30)
-------------------
- Fix XForm permissions not applied after transferring project via management command
  `PR #2770 <https://github.com/onaio/onadata/pull/2770>`
  [@kelvin-muchiri]
- Ensure projects are returned in the reverse order of creation
  `PR #2768 <https://github.com/onaio/onadata/pull/2768>`
  [@FrankApiyo]
- Optimise CSV export by saving columns
  `PR #2762 <https://github.com/onaio/onadata/pull/2762>`
  [@kelvin-muchiri]

v4.11.2(2025-01-22)
-------------------
- Fix exception Instance.DoesNotExist when registering Instance repeats
  `PR #2763 <https://github.com/onaio/onadata/pull/2763>`
  [@kelvin-muchiri]
- Allow unapproved submissions when registering export repeats
  `PR #2764 <https://github.com/onaio/onadata/pull/2764>`
  [@kelvin-muchiri]
- Update ona-oidc to v1.1.3
  `PR #2766 <https://github.com/onaio/onadata/pull/2766>`
  [@FrankApiyo]

v4.11.1(2025-01-17)
-------------------
- Do not create export register when Instance is saved
  `PR #2760 <https://github.com/onaio/onadata/pull/2760>`
  [@kelvin-muchiri]

v4.11.0(2025-01-14)
-------------------
- CSV export optimisation
  `PR #2755 <https://github.com/onaio/onadata/pull/2755>`
  [@kelvin-muchiri]
- Add GeoJSON attachment params to EXPORT_OPTIONS
  `PR #2757 <https://github.com/onaio/onadata/pull/2757>`
  [@FrankApiyo]

v4.10.1(2025-01-07)
-------------------
- Fix CSV import error for a form that defines Entities
  `PR #2754 <https://github.com/onaio/onadata/pull/2754>`
  [@kelvin-muchiri]
- Security updates
  `PR #2750 <https://github.com/onaio/onadata/pull/2750>`
  [@kelvin-muchiri]

v4.10.0(2024-12-02)
--------------------
- Add management command to restore soft deleted form
  `PR #2744 <https://github.com/onaio/onadata/pull/2744>`
  [@kelvin-muchiri]
- fix: ensure xform GET query parameter is numeric
  `PR #2743 <https://github.com/onaio/onadata/pull/2743>`
  [@ukanga]
- Check error message in response
  `PR #2742 <https://github.com/onaio/onadata/pull/2742>`
  [@ukanga]
- fix: value error exception for non numeric project id
  `PR #2741 <https://github.com/onaio/onadata/pull/2741>`
  [@ukanga]
- Delete bulk submissions asynchronously
  `PR #2738 <https://github.com/onaio/onadata/pull/2738>`
  [@kelvin-muchiri]

v4.9.2(2024-11-18)
------------------
- Security updates
  `PR #2729 <https://github.com/onaio/onadata/pull/2729>`
  [@kelvin-muchiri]
- Invalidate XForm list cache when form is published/replaced
  `PR #2730 <https://github.com/onaio/onadata/pull/2730>`
  [@kelvin-muchiri]
- Update pre commit install instructions
  `PR #2723 <https://github.com/onaio/onadata/pull/2723>`
  [@kelvin-muchiri]
- Update to oidc v1.1.2
  `PR #2736 <https://github.com/onaio/onadata/pull/2736>`
  [@ukanga]
- Security updates
  `PR #2737 <https://github.com/onaio/onadata/pull/2737>`
  [@kelvin-muchiri]
- Ensure geojson exports creation process is idempotent
  `PR #2734 <https://github.com/onaio/onadata/pull/2734>`
  [@FrankApiyo]
- [fix] Lookup only models where the parent is h:head
  `PR #2733 <https://github.com/onaio/onadata/pull/2733>`
  [@ukanga]

v4.9.1(2024-10-23)
------------------
- Fix extra columns excluded in DataView CSV export
  `PR #2727 <https://github.com/onaio/onadata/pull/2727>`
  [@kelvin-muchiri]
- Remove deleted_by serializer field for Dataviews
  `PR #2721 <https://github.com/onaio/onadata/pull/2721>`
  [@FrankApiyo]

v4.9.0(2024-10-22)
------------------
- Update pre-commit hooks
  `PR #2717 <https://github.com/onaio/onadata/pull/2717>`
  [@kelvin-muchiri]
- Add/remove user from organization synchronously
  `PR #2715 <https://github.com/onaio/onadata/pull/2715>`
  [@kelvin-muchiri]
- Redirect client to download media directly from Amazon S3 / Azure Storage
  `PR #2713 <https://github.com/onaio/onadata/pull/2713>`
  [@kelvin-muchiri]
- Add organization email to organization profile instead of adding to organization user
  `PR #2712 <https://github.com/onaio/onadata/pull/2712>`
  [@FrankApiyo]
- Disable sending of activation email when creating organization
  `PR #2710 <https://github.com/onaio/onadata/pull/2710>`
  [@kelvin-muchiri]

v4.8.0(2024-09-23)
------------------
- Update ona-oidc version to 1.1.1
  `PR #2708 <https://github.com/onaio/onadata/pull/2708>`
  [@FrankApiyo]
- Add support for OR operation data filter for date fields
  `PR #2701 <https://github.com/onaio/onadata/pull/2704>`
  [@kelvin-muchiri]

v4.7.1(2024-09-16)
------------------
- Use chunked queryset when iterating queryset
  `PR #2701 <https://github.com/onaio/onadata/pull/2701>`
  [@kelvin-muchiri]

v4.7.0(2024-09-16)
------------------
- Add logging to project view page: add why we get 400 in log
  `PR #2699 <https://github.com/onaio/onadata/pull/2699>`
  [@FrankApiyo]
- Add missing model index changes
  `PR #2697 <https://github.com/onaio/onadata/pull/2697>`
  [@kelvin-muchiri]
- Add index for logger_xform and logger_project deleted_at fields
  `PR #2696 <https://github.com/onaio/onadata/pull/2696>`
  [@FrankApiyo]
- Pin submission post processing actions to master database
  `PR #2694 <https://github.com/onaio/onadata/pull/2694>`
  [@kelvin-muchiri]
- Add config to disable user creation
  `PR #2688 <https://github.com/onaio/onadata/pull/2688>`
  [@ciremusyoka]
- Add support for creating Entity via API
  `PR #2683 <https://github.com/onaio/onadata/pull/2683>`
  [@kelvin-muchiri]
- Use eventual consistency to update EntityList num_entities
  `PR #2651 <https://github.com/onaio/onadata/pull/2651>`
  [@kelvin-muchiri]

v4.6.0(2024-09-02)
------------------
- Cache xform list results
  `PR #2692 <https://github.com/onaio/onadata/pull/2692>`
  [@kelvin-muchiri]

v4.5.2(2024-08-30)
------------------
- Add CustomScopedRateThrolle throttling class
  `PR #2685 <https://github.com/onaio/onadata/pull/2689>`
  [@FrankApiyo]

v4.5.1(2024-08-30)
------------------
- Add throttle scopes for xform_list and xform_submission viewsets
  `PR #2685 <https://github.com/onaio/onadata/pull/2685>`
  [@FrankApiyo]

v4.5.0(2024-08-28)
------------------
- Fix argument of type 'ProjectUserObjectPermission' is not iterable
  `PR #2682 <https://github.com/onaio/onadata/pull/2682>`
  [@kelvin-muchiri]
- Updated docker file to use latest base images
  `PR #2680 <https://github.com/onaio/onadata/pull/2680>`
  [@ukanga]
- Add support for downloading EntityList dataset
  `PR #2678 <https://github.com/onaio/onadata/pull/2678>`
  [@kelvin-muchiri]
- Fix exception thrown when updating organization profile
  `PR #2677 <https://github.com/onaio/onadata/pull/2677>`
  [@FrankApiyo]
- Create Entity only if submission is approved when form submission review is enabled
  `PR #2673 <https://github.com/onaio/onadata/pull/2673>`
  [@kelvin-muchiri]
- docker: Use latest build of python-deps
  `PR #2670 <https://github.com/onaio/onadata/pull/2670>`
  [@ukanga]
- Fix stale data sent to rest services after editing submission
  `PR #2667 <https://github.com/onaio/onadata/pull/2667>`
  [@kelvin-muchiri]
- Add ability to have configurable Django admin path
  `PR #2666 <https://github.com/onaio/onadata/pull/2666>`
  [@kelvin-muchiri]
- User per-role cache key for the organization_profile_viewset
  `PR #2665 <https://github.com/onaio/onadata/pull/2665>`
  [@FrankApiyo]

v4.4.0(2024-08-13)
------------------
- Fix untracked Django's view of migration state
  `PR #2663 <https://github.com/onaio/onadata/pull/2663>`
  [@kelvin-muchiri]
- Convert Entities docs from markdown into restructured text format
  `PR #2662 <https://github.com/onaio/onadata/pull/2662>`
  [@kelvin-muchiri]
- Handle exceptions from running migrations
  `PR #2661 <https://github.com/onaio/onadata/pull/2661>`
  [@kelvin-muchiri]
- Add ability to delete Entities in bulk
  `PR #2660 <https://github.com/onaio/onadata/pull/2660>`
  [@kelvin-muchiri]
- Add Entities documentation to Sphinx table of contents tree
  `PR #2659 <https://github.com/onaio/onadata/pull/2659>`
  [@kelvin-muchiri]
- Patch update django, sqlparse and certifi packages
  `PR #2657 <https://github.com/onaio/onadata/pull/2657>`
  [@KipSigei]

v4.3.4(2024-07-29)
------------------
- Entities search
  `PR #2643 <https://github.com/onaio/onadata/pull/2643>`
  [@kelvin-muchiri]
- Optimize updates to project `date_modified` field when submitting data
  `PR #2642 <https://github.com/onaio/onadata/pull/2642>`
  [@KipSigei]
- Add support for defining Entity properties within grouped sections
  `PR #2644 <https://github.com/onaio/onadata/pull/2644>`
  [@kelvin-muchiri]
- Remove default ordering on XForm, Attachment model
  `PR #2645 <https://github.com/onaio/onadata/pull/2645>`
  [@kelvin-muchiri]
- Cache XForm manifest data
  `PR #2646 <https://github.com/onaio/onadata/pull/2646>`
  [@kelvin-muchiri]
- Exclude deleted Entities from form's manifest data by
  `PR #2648 <https://github.com/onaio/onadata/pull/2648>`
  [@kelvin-muchiri]
- Add email field to the organization serializer
  `PR #2647 <https://github.com/onaio/onadata/pull/2647>`
  [@FrankApiyo]
- Use actual User, Group instances in migration file
  `PR #2655 <https://github.com/onaio/onadata/pull/2655>`
  [@kelvin-muchiri]

v4.3.3(2024-07-10)
------------------
- Add Entity related data to forms on project retrieve endpoint
  `PR #2639 <https://github.com/onaio/onadata/pull/2639>`
  [@kelvin-muchiri]
- Ignore EntityList model permissions on API endpoints
  `PR #2635 <https://github.com/onaio/onadata/pull/2635>`
  [@kelvin-muchiri]
- Docs update
  `PR #2629 <https://github.com/onaio/onadata/pull/2629>`
  [@ukanga]
- Make pending migrations
  `PR #2632 <https://github.com/onaio/onadata/pull/2632>`
  [@kelvin-muchiri]
- Check attempts is truthy before int comparison
  `PR #2618 <https://github.com/onaio/onadata/pull/2618>`
  [@ukanga]
- Tune migration performance
  `PR #2631 <https://github.com/onaio/onadata/pull/2631>`
  [@kelvin-muchiri]

v4.3.2(2024-07-02)
------------------
- Security Updates
  `PR #2624 <https://github.com/onaio/onadata/pull/2624>`
  [@KipSigei]
- Cleanup github action yaml file
  `PR #2627 <https://github.com/onaio/onadata/pull/2627>`
  [@ukanga]

v4.3.1(2024-06-28)
------------------
- Fix 0 integer, decimal values parsed as string when saving json
  `PR #2621 <https://github.com/onaio/onadata/pull/2621>`
  [@kelvin-muchiri]

v4.3.0(2024-06-26)
------------------
- Separate ecr image build to use arm64 runner for arm64 builds
  `PR #2620 <https://github.com/onaio/onadata/pull/2620>`
  [@kelvin-muchiri]
- Add Entity updates
  `PR #2592 <https://github.com/onaio/onadata/pull/2592>`
  [@kelvin-muchiri]
- Update messaging endpoint docs
  `PR #2616 <https://github.com/onaio/onadata/pull/2616>`
  [@KipSigei]
- Fix ValueError for User instance primary key in password validation
  `PR #2613 <https://github.com/onaio/onadata/pull/2613>`
  [@KipSigei]

v4.2.2(2024-06-06)
------------------
- Add support for merged dataset geojson format on endpoint /api/v1/data/<form_id>
  `PR #2608 <https://github.com/onaio/onadata/pull/2608>`
  [@kelvin-muchiri]

v4.2.1(2024-06-04)
------------------
- Update Metadata action to capture tags
  `PR #2610 <https://github.com/onaio/onadata/pull/2610>`
  [@KipSigei]

v4.2.0(2024-06-03)
------------------
- Add support for Entities
  `PR #2504 <https://github.com/onaio/onadata/pull/2504>`
  [@kelvin-muchiri]
- Optimize attachment xform migration
  `PR #2599 <https://github.com/onaio/onadata/pull/2599>`
  [@kelvin-muchiri]
- Fix exception thrown when deleting export
  `PR #2600 <https://github.com/onaio/onadata/pull/2600>`
  [@kelvin-muchiri]
- Fix merged dataset permissions not applied on share
  `PR #2598 <https://github.com/onaio/onadata/pull/2598>`
  [@kelvin-muchiri]
- Rebuild docker image with pyenv and on Ubuntu 22.04 runtime image.
  `PR #2597 <https://github.com/onaio/onadata/pull/2597>`
  [@ukanga]
- Set permissions for merged dataset asynchronously
  `PR #2600 <https://github.com/onaio/onadata/pull/2600>`
  [@kelvin-muchiri]

v4.1.0(2024-05-03)
------------------
- Fix API docs not created when building image
  `PR #2589 <https://github.com/onaio/onadata/pull/2589>`
  [@kelvin-muchiri]
- Add xform to attachment model
  `PR #2587 <https://github.com/onaio/onadata/pull/2587>`
  [@ukanga]

v4.0.1(2024-04-15)
------------------
- When an odk token expires is None, deactivate and replace
  `PR #2583 <https://github.com/onaio/onadata/pull/2583>`
  [@FrankApiyo]
- Flatten select multiples in repeating sections during CSV import
  `PR #2578 <https://github.com/onaio/onadata/pull/2578>`
  [@kelvin-muchiri]

v4.0.0(2024-04-08)
------------------
- Remove redundant Dockerfile used for development
  `PR #2575 <https://github.com/onaio/onadata/pull/2575>`
  [@kelvin-muchiri]
- Add user to organization asynchronously
  `PR #2574 <https://github.com/onaio/onadata/pull/2574>`
  [@kelvin-muchiri]
- Upgrade to Django 4.2
  `PR #2572 <https://github.com/onaio/onadata/pull/2572>`
  [@ukanga]

v3.19.0(2024-03-26)
-------------------
- Security Remediations
  `PR #2569 <https://github.com/onaio/onadata/pull/2569>`
  [@KipSigei]
- Add Instance History indexing to checksum & uuid fields
  `PR #2564 <https://github.com/onaio/onadata/pull/2564>`
  [@KipSigei]
- Add migration to update old enketo urls
  `PR #2552 <https://github.com/onaio/onadata/pull/2552>`
  [@ciremusyoka]
- Ignore child questions of grouped sections within repeating sections during CSV export
  `PR #2559 <https://github.com/onaio/onadata/pull/2559>`
  [@kelvin-muchiri]

v3.18.2(2024-02-23)
-------------------
- Improve perfomance of /status endpoint
  `PR #2551 <https://github.com/onaio/onadata/pull/2558>`
  [@FrankApiyo]

v3.18.1(2024-02-21)
-------------------
- Fix bug invalid endpoint when fetching media files
  `PR #2551 <https://github.com/onaio/onadata/pull/2551>`
  [@kelvin-muchiri]

v3.18.0(2024-02-05)
-------------------
- Fix SQL syntax error when grouping by select one
  `PR #2549 <https://github.com/onaio/onadata/pull/2549>`
  [@KipSigei]
- Process Instance metadata from light tasks synchronously
  `PR #2547 <https://github.com/onaio/onadata/pull/2547>`
  [@kelvin-muchiri]

v3.17.3(2024-01-15)
-------------------
- Explicitly set AWS_S3_ENDPOINT_URL in boto3 configs
  `PR #2540 <https://github.com/onaio/onadata/pull/2540>`
  [@KipSigei]

v3.17.2(2023-12-18)
-------------------
- Security Updates
  `PR #2529 <https://github.com/onaio/onadata/pull/2529>`
  [@KipSigei]
- Enable Token Authentication on Form List API
  `PR #2525 <https://github.com/onaio/onadata/pull/2525>`
  [@KipSigei]
- Set AWS credentials when generating pre-signed URLS
  `PR #2527 <https://github.com/onaio/onadata/pull/2527>`
  [@ukanga]

v3.17.1(2023-12-11)
-------------------
- Enable TokenAuthentication on briefcase viewset
  `PR #2523 <https://github.com/onaio/onadata/pull/2523>`
  [@KipSigei]
- Fix stale data sent to RapidPro when asynchronous processing of submissions is enabled
  `PR #2522 <https://github.com/onaio/onadata/pull/2522>`
  [@kelvin-muchiri]

v3.17.0(2023-11-24)
-------------------
- Create Composite Index for xform_id and id fields
  `PR #2519 <https://github.com/onaio/onadata/pull/2519>`
  [@KipSigei]
- Filter out soft-deleted xforms from project forms endpoint
  `PR #2515 <https://github.com/onaio/onadata/pull/2515>`
  [@KipSigei]
- Check length of paginated instances in briefcase viewset
  `PR #2517 <https://github.com/onaio/onadata/pull/2517>`
  [@KipSigei]

v3.16.0(2023-11-23)
-------------------
- Add custom template tag: settings_value
  `PR #2510 <https://github.com/onaio/onadata/pull/2510>`
  [@FrankApiyo]
- Enhancement: Handle Statement Timeout in Briefcase Viewset
  `PR #2508 <https://github.com/onaio/onadata/pull/2508>`
  [@KipSigei]
- Trigger database call to correctly capture OperationalError
  `PR #2513 <https://github.com/onaio/onadata/pull/2513>`
  [@KipSigei]
- Upgrade Django for omitted requirements files
  `PR #2512 <https://github.com/onaio/onadata/pull/2512>`
  [@kelvin-muchiri]

v3.15.0(2023-11-17)
-------------------
- Upgrade Django to version 3.2.23
  `PR #2507 <https://github.com/onaio/onadata/pull/2507>`
  [@kelvin-muchiri]
- Custom project invitation template
  `PR #2506 <https://github.com/onaio/onadata/pull/2506>`
  [@kelvin-muchiri]
- Soft delete xform from legacy UI
  `PR #2506 <https://github.com/onaio/onadata/pull/2503>`
  [@FrankApiyo]

v3.14.4(2023-11-07)
-------------------
- Bump oidc version to v1.0.3
  `PR #2501 <https://github.com/onaio/onadata/pull/2501>`
  [@kelvin-muchiri]
- Improve performance for attachments xform meta permissions check
  `PR #2499 <https://github.com/onaio/onadata/pull/2499>`
  [@KipSigei]
- Create user auth token if doesn't exist upon retrieval
  `PR #2496 <https://github.com/onaio/onadata/pull/2496>`
  [@ciremusyoka]

v3.14.3(2023-10-30)
-------------------
- Stream response on endpoint /<username>/xformsManifest/<form_id>
  `PR #2493 <https://github.com/onaio/onadata/pull/2493>`
  [@kelvin-muchiri]
- Allow only authenticated users with correct permissions to download media
  `PR #2492 <https://github.com/onaio/onadata/pull/2492>`
  [@KipSigei]

v3.14.2(2023-10-19)
-------------------
- Gracefully handle empty geoshapes and geotraces in data
  `PR #2489 <https://github.com/onaio/onadata/pull/2489>`
  [@KipSigei]
- Save XML to JSON data in pre-save
  `PR #2486 <https://github.com/onaio/onadata/pull/2486>`
  [@kelvin-muchiri]

v3.14.1(2023-10-09)
-------------------
- Rebuilding to pick the latest google export changes.
  [@kelvin-muchiri]

v3.14.0(2023-10-02)
-------------------
- Ensure sas token is appended to azure blob attachment url
  `PR #2482 <https://github.com/onaio/onadata/pull/2482>`
  [@KipSigei]
- Ensure geotrace and geoshape in repeats is included in GeoJSON data endpoint
  `PR #2478 <https://github.com/onaio/onadata/pull/2478>`
  [@KipSigei]
- Data endpoint enhancements
  `PR #2477 <https://github.com/onaio/onadata/pull/2477>`
  [@kelvin-muchiri]

v3.13.1(2023-09-13)
-------------------
- Revert to have data exports default sorting by id
  `PR #2474 <https://github.com/onaio/onadata/pull/2474>`
  [@kelvin-muchiri]

v3.13.0(2023-09-04)
-------------------
- Add project and form level odk submission-list and download endpoints
  `PR #2451 <https://github.com/onaio/onadata/pull/2451>`
  [@KipSigei]
- Fix async submission count discrepancy
  `PR #2469 <https://github.com/onaio/onadata/pull/2469>`
  [@KipSigei]

v3.12.2(2023-08-24)
-------------------
- Solve intermittent bug where form permissions are not applied for new forms
  `PR #2470 <https://github.com/onaio/onadata/pull/2470>`
  [@kelvin-muchiri]
- Enhance performance when exporting data on endpoint api/v1/data/<form_id>.<format>
  `PR #2460 <https://github.com/onaio/onadata/pull/2460>`
  [@kelvin-muchiri]

v3.12.1(2023-08-14)
-------------------

- Fix pagination on endpoint /api/v2/open-data/<id>/data returning duplicates
  `PR #2467 <https://github.com/onaio/onadata/pull/2467>`
  [@kelvin-muchiri]
- Update dependencies
  `PR @2466 <https://github.com/onaio/onadata/pull/2466>`
  [@KipSigei]
- Fix attribute error when uploading xls datasets
  `PR #2465 <https://github.com/onaio/onadata/pull/2465>`
  [@FrankApiyo]

v3.12.0(2023-08-07)
-------------------

- Add indexes to instance model date fields
  `PR #2393 <https://github.com/onaio/onadata/pull/2393>`
  [@KipSigei]

v3.11.0(2023-07-28)
-------------------

- Ensure onadata can work in a multi-domain setup
  `PR #2450 <https://github.com/onaio/onadata/pull/2450>`
  [@FrankApiyo]
- Fix AttributeError: 'ExportBuilder' object has no attribute 'to_google_sheets'
  `PR #2458 <https://github.com/onaio/onadata/pull/2458>`
  [@kelvin-muchiri]
- Enhance performance of open-data endpoint api/v2/open-data/<uuid>/data
  `PR #2456 <https://github.com/onaio/onadata/pull/2456>`
  [@kelvin-muchiri]
- Fix AttributeError: 'NoneType' object has no attribute 'strip' when exporting form data
  `PR #2453 <https://github.com/onaio/onadata/pull/2453>`
  [@kelvin-muchiri]
- Add ability to create, update project invitations
  `PR #2430 <https://github.com/onaio/onadata/pull/2430>`
  [@kelvin-muchiri]

v3.10.1(2023-07-20)
-------------------

- Upgrade django to v3.2.20
  `PR #2454 <https://github.com/onaio/onadata/pull/2454>`
  [@KipSigei]
- Optimize attachments endpoint
  `PR #2452 <https://github.com/onaio/onadata/pull/2452>`
  [@KipSigei]

v3.10.0(2023-07-03)
-------------------

- Add task to permanently delete soft-deleted submissiions
  `PR #2446 <https://github.com/onaio/onadata/pull/2446>`
  [@KipSigei]
- Update sqlparse package to fix security vulnerability
  `PR #2447 <https://github.com/onaio/onadata/pull/2447>`
  [@KipSigei]
- Add ability to permanently delete submissions
  `PR #2437 <https://github.com/onaio/onadata/pull/2437>`
  [@KipSigei]
- Update pyxform version to v1.12.0 with case management support
  `PR #2341 <https://github.com/onaio/onadata/pull/2341>`
  [@KipSigei]

v3.9.2(2023-06-19)
------------------

- Fix open-data endpoint timeout bug
  `PR #2435 <https://github.com/onaio/onadata/pull/2435>`
  [@kelvin-muchiri]

v3.9.1(2023-06-07)
------------------

- Add configurable timeouts for webhook requests
  `PR #2419 <https://github.com/onaio/onadata/pull/2419>`
  [@DavisRayM]
- Handle AttributeError returned when element is None
  `PR #2421 <https://github.com/onaio/onadata/pull/2421>`
  [@DavisRayM]
- Fix xlsx export bug on UI
  `PR #2426 <https://github.com/onaio/onadata/pull/2426>`
  [@KipSigei]
- Fix unbound local error exception
  `PR #2428 <https://github.com/onaio/onadata/pull/2428>`
  [@KipSigei]
- Upgrade django to v3.2.19
  `PR #2429 <https://github.com/onaio/onadata/pull/2429>`
  [@KipSigei]

v3.9.0(2023-05-02)
-----------------

- Add azure token to media files urls
  `PR #2388 <https://github.com/onaio/onadata/pull/2388>`
  [@ciremusyoka]
- Pass user-provided values as parameters
  `PR #2394 <https://github.com/onaio/onadata/pull/2394>`
  [@KipSigei]
- Handle scenario where an inactive user is part of an Organization
  `PR #2374 <https://github.com/onaio/onadata/pull/2374>`
  [@DavisRayM]
- Dependabot updates
  `PR #2397 <https://github.com/onaio/onadata/pull/2397>`
  [@KipSigei]
- Allow authenticated users to download public form exports
  `PR #2396 <https://github.com/onaio/onadata/pull/2396>`
  [@ciremusyoka]
- Update savreaderwriter version
  `PR #2399 <https://github.com/onaio/onadata/pull/2399>`
  [@DavisRayM]
- ignore .python-version
  `PR #2402 <https://github.com/onaio/onadata/pull/2402>`
  [@kelvin-muchiri]
- fix bug NoneType object has no attribute push
  `PR #2403 <https://github.com/onaio/onadata/pull/2403>`
  [@kelvin-muchiri]
- Fix IndexError exception raised when comparing functions
  `PR #2408 <https://github.com/onaio/onadata/pull/2403>`
  [@DavisRayM]
- Bump base image
  [@DavisRayM]
  `PR #2409 <https://github.com/onaio/onadata/pull/2409>`
- Add statistics endpoint for actstream actions
  `PR #2390 <https://github.com/onaio/onadata/pull/2390>`
  [@DavisRayM]
- Prevent numeric usernames on user creation
  [@KipSigei]
  `PR #2407 <https://github.com/onaio/onadata/pull/2407>`
- Assign default team project role to users
  `PR #2401 <https://github.com/onaio/onadata/pull/2401>`
  [@DavisRayM]
- [SAV Exports] Ensure duplicate metadata fields are handled accordingly
  `PR #2412 <https://github.com/onaio/onadata/pull/2412>`
  [@DavisRayM]
- Strengthen password standards for users
  `PR #2414 <https://github.com/onaio/onadata/pull/2414>`
  [@DavisRayM]

v3.8.6(2023-03-07)
------------------
- Handle cases of duplicate metadata fields within exports
  `PR #2385 <https://github.com/onaio/onadata/pull/2385>`_
  [@DavisRayM]
- Update dependencies
  `PR #2387 <https://github.com/onaio/onadata/pull/2387>`_
  [@DavisRayM]
- Add backward compatibility for existing .xls form downloads
  `PR #2383 <https://github.com/onaio/onadata/pull/2383>`_
  [@KipSigei]

v3.8.5(2023-02-22)
------------------
- Fix: FieldError: Cannot resolve keyword 'json' into field from Attachment model
  `PR #2380 <https://github.com/onaio/onadata/pull/2380>`_
  [@FrankApiyo]

v3.8.4(2023-02-20)
------------------
- Fix choice labels bug on filtered dataset exports
  `PR #2372 <https://github.com/onaio/onadata/pull/2372>`_
  [@KipSigei]
- Fix: Media endpoint currently returns an empty list for filtered and merged datasets
  `PR #2371 <https://github.com/onaio/onadata/pull/2371>`_
  [@FrankApiyo]

v3.8.3(2023-02-14)
------------------
- Filter out deleted submissiions from linked GeoJSON
  `PR #2371 <https://github.com/onaio/onadata/pull/2371>`_
  [@KipSigei]

v3.8.2(2023-02-07)
------------------
- Remove spaces from user-agent cached key
  `PR #2369 <https://github.com/onaio/onadata/pull/2369>`_
  [@KipSigei]
- Correctly remove group name for GPS field headers for xlsx exports
  `PR #2364 <https://github.com/onaio/onadata/pull/2364>`_
  [@KipSigei]

v3.8.1(2023-02-03)
------------------
- Add custom throttling class
  `PR #2365 <https://github.com/onaio/onadata/pull/2365>`_
  [@DavisRayM]

v3.8.0(2023-02-01)
------------------
- Ensure that the user row is selected alongside the Token
  `PR #2362 <https://github.com/onaio/onadata/pull/2362>`_
  [@FrankApiyo]
- Render filtered datasets and merged datasets as geojson
  `PR #2360 <https://github.com/onaio/onadata/pull/2360>`_
  [@FrankApiyo]
- Fix an issue where GPS Data within a group is not correctly extracted when group name is removed
  `PR #2355 <https://github.com/onaio/onadata/pull/2355>`_
  [@DavisRayM]
- Update setuptools & futures packages
  `PR #2353 <https://github.com/onaio/onadata/pull/2353>`_
  [@DavisRayM]
- Ensure external select to csv conversion works as expected
  `PR #2349 <https://github.com/onaio/onadata/pull/2349>`_
  [@DavisRayM]
- Return correct geojson for polygons and geotrace data
  `PR #2348 <https://github.com/onaio/onadata/pull/2348>`_
  [@FrankApiyo]
- Ensure Excel exports are in .xlsx format
  `PR #2346 <https://github.com/onaio/onadata/pull/2346>`_
  [@KipSigei]
- Ensure user profiles are created before building user permissions object
  `PR #2344 <https://github.com/onaio/onadata/pull/2344>`_
  [@KipSigei]

v3.7.1(2022-12-21)
------------------

- Formbuilder permission changes
  `PR #2345 <https://github.com/onaio/onadata/pull/2345>`_
  [@DavisRayM]

3.7.0(2022-12-07)
------------------
- Update GeoJSON endpoint to filter by instances with geoms
  `PR #2335 <https://github.com/onaio/onadata/pull/2335>`_
  [@KipSigei]
- Propagate project permissions to all KPI Assets
  `PR #2336 <https://github.com/onaio/onadata/pull/2336>`_
  [@DavisRayM]

3.6.2(2022-11-18)
------------------
- CSP Updates
  `PR #2337 <https://github.com/onaio/onadata/pull/2337>`_

v3.6.1(2022-11-10)
------------------
- Retry post submission processing tasks if submission is not found
  `PR #2333 <https://github.com/onaio/onadata/pull/2333>`_

v3.6.0(2022-10-31)
------------------
- Update dependencies & update flaky tests
  `PR #2327 <https://github.com/onaio/onadata/pull/2327>`_
  [@DavisRayM]
- Refresh google credentials once expired/invalid
  `PR #2326 <https://github.com/onaio/onadata/pull/2326>`_
  [@FrankApiyo]
- Update github action workflows
  `PR #2325 <https://github.com/onaio/onadata/pull/2325>`_
  [@DavisRayM]

v3.5.0(2022-10-06)
------------------
- Fix org members permissions
  `PR #2323 <https://github.com/onaio/onadata/pull/2323>`_
  [@KipSigei]
- Add pagination to projects endpoint
  `PR #2320 <https://github.com/onaio/onadata/pull/2320>`_
  [@KipSigei]
- Add pagination to forms endpoint
  `PR #2319 <https://github.com/onaio/onadata/pull/2319>`_
  [@KipSigei]

v3.4.0(2022-09-22)
------------------
- Order submission URLs correctly
  `PR #2313 <https://github.com/onaio/onadata/pull/2313>`_
  [@ciremusyoka]
- Check number of media files in test
  `PR #2314 <https://github.com/onaio/onadata/pull/2314>`_
  [@ukanga]
- Remove group name prefix for grouped gps fields
  `PR #2316 <https://github.com/onaio/onadata/pull/2316>`_
  [@KipSigei]
- Update CI Badge
  `PR #2317 <https://github.com/onaio/onadata/pull/2317>`_
  [@DavisRayM]

v3.3.2(2022-08-31)
------------------
- Update application dependencies to address security vulnerabilities
  `PR #2309 <https://github.com/onaio/onadata/pull/2309>`_
  [@DavisRayM]
- Remove username max_length constraint in ShareProjectSerializer
  `PR #2311 <https://github.com/onaio/onadata/pull/2311>`_
  [@KipSigei]
- Switch to prospector to do static analysis
  `PR #2310 <https://github.com/onaio/onadata/pull/2310>`_
  [@ukanga]
- Send Trivy summary to Slack
  `PR #2306 <https://github.com/onaio/onadata/pull/2306>`_
  [@DavisRayM]
- Fix typo while retrieving configurations
  `PR #2305 <https://github.com/onaio/onadata/pull/2305>`_
  [@DavisRayM]
- Handle data only repeat structure
  `PR #2304 <https://github.com/onaio/onadata/pull/2304>`_
  [@ukanga]
- Ensure the default ignored flake8 errors are actually ignored
  `PR #2302 <https://github.com/onaio/onadata/pull/2302>`_
  [@DavisRayM]

v3.3.1(2022-08-22)
------------------
- Fix boto3 configs typo
  `PR #2305 <https://github.com/onaio/onadata/pull/2305>`_
  [@DavisRayM]

v3.3.0(2022-08-22)
------------------
- Correctly configure S3 client when generating presigned URLs
  `PR #2301 <https://github.com/onaio/onadata/pull/2301>`_
  [@DavisRayM]
- Fix external choices form uploads
  `PR #2300 <https://github.com/onaio/onadata/pull/2300>`_
  [@KipSigei]
- Fix AWS storage class typo
  `PR #2298 <https://github.com/onaio/onadata/pull/2298>`_
  [@KipSigei]
- Update `generate_platform_stats` management command with extra columns
  `PR #2297 <https://github.com/onaio/onadata/pull/2297>`_
  [@DavisRayM]
- Add ability to paginate geojson responses
  `PR #2295 <https://github.com/onaio/onadata/pull/2295>`_
  [@KipSigei]

v3.2.0(2022-07-13)
------------------

- Fix an issue when trying to access azure attachments with the suffix query param
  `PR #2289 <https://github.com/onaio/onadata/pull/2289>`_
  [@DavisRayM]

v3.1.1(2022-07-08)
------------------

- Update translate template tag
  `PR #2289 <https://github.com/onaio/onadata/pull/2289>`_
  [@DavisRayM]
- Update Azure dependencies
  `PR #2267 <https://github.com/onaio/onadata/pull/2267>`_
  [@DavisRayM]

v3.1.0(2022-07-08)
------------------

- Add dependabot configuration and trivy scans PR
  `PR #2262 <https://github.com/onaio/onadata/pull/2262>`_
  [@DavisRayM]
- Add CSP Support
  `PR #2270 <https://github.com/onaio/onadata/pull/2270>`_
  [@ukanga]
- Link a dataset as GeoJSON
  `PR #2272 <https://github.com/onaio/onadata/pull/2272>`_
  [@KipSigei]
- Run Docker build workflows on main branch
  `PR #2275 <https://github.com/onaio/onadata/pull/2275>`_
  [@DavisRayM]
- Show correct form validation errors
  `PR #2278 <https://github.com/onaio/onadata/pull/2278>`_
  [@KipSigei]
- Upgrade Django to v3.2.14
  `PR #2278 <https://github.com/onaio/onadata/pull/2278>`_
  [@KipSigei]

v3.0.4(2022-06-14)
------------------

- Add geojson simplestyle-spec support
  `PR #2255 <https://github.com/onaio/onadata/pull/2255>`_
  [@KipSigei]
- Fix data type of filtered /data JSON response
  `PR #2256 <https://github.com/onaio/onadata/pull/2256>`_
  [@ukanga]
- Use xlsx file object instead of absolute path
  `PR #2257 <https://github.com/onaio/onadata/pull/2257>`_
  [@KipSigei]
- Add netcat to allow liveness/readiness probes that make use of open port checks.
  `PR #2259 <https://github.com/onaio/onadata/pull/2259>`_
  [@ukanga]
- Fix netcat package include in Dockerfile
  `PR #2260 <https://github.com/onaio/onadata/pull/2260>`_
  [@ukanga]

v3.0.3(2022-06-03)
------------------

- current_task is Instance of task being executed, or None
  `PR #2246 <https://github.com/onaio/onadata/pull/2246>`_
  [@ukanga]
- Revert "Add additional scopes required when refreshing tokens"
  `PR #2249 <https://github.com/onaio/onadata/pull/2249>`_
  [@DavisRayM]
- Use updated savreaderwriter to allow SAV exports
  `PR #2248 <https://github.com/onaio/onadata/pull/2248>`_
  [@ukanga]
- Handle parse error in submissions
  `PR #2247 <https://github.com/onaio/onadata/pull/2247>`_
  [@ukanga]
- Use sentry-sdk
  `PR #2251 <https://github.com/onaio/onadata/pull/2251>`_
  [@ukanga]

v3.0.2(2022-05-26)
------------------

- Add additional required google sheets scopes
  `PR #2244 <https://github.com/onaio/onadata/pull/2244>`_
  [@DavisRayM]

v3.0.1(2022-05-25)
------------------

- Fix xlsx url upload
  `PR #2238 <https://github.com/onaio/onadata/pull/2238>`_
  [@KipSigei]
- Update reserved usernames list
  `PR #2239 <https://github.com/onaio/onadata/pull/2239>`_
  [@DavisRayM]

v3.0.0(2022-05-20)
------------------

- Upgrade to latest Pyxform version
  `PR #2227 <https://github.com/onaio/onadata/pull/2227>`_
  [@KipSigei]
- Sync dependencies
  `PR #2233 <https://github.com/onaio/onadata/pull/2233>`_
  [@KipSigei}
- Upgrade dependencies for Django 3.x upgrade
  `PR #2230 <https://github.com/onaio/onadata/pull/2230>`_
  [@ukanga @KipSigei @DavisRayM]

v2.5.20(2022-04-11)
-------------------

- Install uwsgitop on the docker builds
  `PR #2216 <https://github.com/onaio/onadata/pull/2216>`_
  [@DavisRayM]
- Handle cases where an export object is not retrievable when creating an external export
  `PR #2220 <https://github.com/onaio/onadata/pull/2220>`_
  [@DavisRayM]
- Bump ona-oidc version to v0.0.10
  `PR #2221 <https://github.com/onaio/onadata/pull/2221>`_
  [@DavisRayM]
- Return an AuthenticationFailed exception instead of a 404 when Enketo token is not retrievable
  `PR #2219 <https://github.com/onaio/onadata/pull/2219>`_
  [@DavisRayM]

v2.5.19(2022-03-23)
-------------------

- Add management command to generate platform statistics
  `PR #2206 <https://github.com/onaio/onadata/pull/2206>`_
  [@DavisRayM]

v2.5.18(2022-03-08)
-------------------

- Fix circular imports on export builder module
  `PR #2208 <https://github.com/onaio/onadata/pull/2208>`_
  [@KipSigei]

v2.5.17(2022-03-08)
-------------------
``Release v2.5.17 has known issues; See `PR #2208 <https://github.com/onaio/onadata/pull/2208>`_``

- Support split select multiple for CSV & XLS exports when random param is set to true
  `PR #2205 <https://github.com/onaio/onadata/pull/2205>`_
  [@KipSigei]

v2.5.16(2022-02-16)
-------------------

- Avoid RuntimeError caused by using keys modified in loop
  `PR #2197 <https://github.com/onaio/onadata/pull/2197>`_
  [@DavisRayM]
- Add support for AzureStorage
  `PR #2199 <https://github.com/onaio/onadata/pull/2199>`_
  [@DavisRayM]

v2.5.15(2022-02-09)
-------------------

- Handle uncaught `StopIteration` exception
  `PR #2192 <https://github.com/onaio/onadata/pull/2174>`_
  [@DavisRayM]
- Add management command that can send out an email with an attachment
  `PR #2193 <https://github.com/onaio/onadata/pull/2193>`_
  [@DavisRayM]
- Utilize queryset iterators for permission retrieval
  `PR #2189 <https://github.com/onaio/onadata/pull/2189>`_
  [@DavisRayM]

v2.5.14(2022-02-01)
-------------------

- Add `xls_available` field to the XFormSerializer
  `PR #2174 <https://github.com/onaio/onadata/pull/2174>`_
  [@DavisRayM]
- Add management command to create user profiles for accounts that don't have them
  `PR #2184 <https://github.com/onaio/onadata/pull/2184>`_
  [@KipSigei]

v2.5.13(2022-01-11)
-------------------

- Disable ARM Docker builds
  `PR #2171 <https://github.com/onaio/onadata/pull/2171>`_
  [@DavisRayM]
- Bump ona-oidc version
  `PR #2172 <https://github.com/onaio/onadata/pull/2172>`_
  `PR #2175 <https://github.com/onaio/onadata/pull/2175>`_
  [@DavisRayM]
- Handle columns in groups and repeats in get_column_by_type
  `PR #2131 <https://github.com/onaio/onadata/pull/2131>`_
  [@ukanga]
- Enforce XForm meta permissions on the attachment viewset
  `PR #2178 <https://github.com/onaio/onadata/pull/2178>`_
  [@DavisRayM]
- Use cache to store submission stats
  `PR #2176 <https://github.com/onaio/onadata/pull/2176>`_
  [@denniswambua]

v2.5.12(2021-11-26)
-------------------

- Ignore form permissions when an Export is from a public form
  `PR #2164 <https://github.com/onaio/onadata/pull/2164>`_
  [@DavisRayM]
- Fix charts group by multiple fields and check content type
  `PR #2151 <https://github.com/onaio/onadata/pull/2151>`_
  [@LeonRomo]
- Fix csv import overwrite which only updated the soft deleted submissions.
  `PR #2166 <https://github.com/onaio/onadata/pull/2166>`_
  [@denniswambua]
- Use auth user model for _submitted_by field stats query
  `PR #2167 <https://github.com/onaio/onadata/pull/2167>`_
  [@denniswambua]
- Bump ona-oidc version to `86d8cd`
  `PR #2169 <https://github.com/onaio/onadata/pull/2169>`_
  [@DavisRayM]
- Default response format to JSON for the Charts endpoint
  `PR #2170 <https://github.com/onaio/onadata/pull/2170>`_
  [@DavisRayM]

v2.5.11(2021-11-01)
-------------------

- Bump the `ona-oidc` requirement to v0.0.8.
  `PR #2162 <https://github.com/onaio/onadata/pull/2162>`_
  [@DavisRayM]
- Return X-OpenRosa-Accept-Content-Length header for requests failing with 401 status code.
  `PR #2152 <https://github.com/onaio/onadata/pull/2152>`_
  [@WinnyTroy]

v2.5.10(2021-10-7)
------------------

- Ensure that `user_profile` is serialized before caching
  `PR #2147 <https://github.com/onaio/onadata/pull/2147>`_
  [@FrankApiyo]
- Clean out related object upon XForm deletion
  `PR 2136 <https://github.com/onaio/onadata/pull/2136>`_
  [@WinnyTroy]
- Allow users to filter by NULL on the data endpoint
  `PR #2144 <https://github.com/onaio/onadata/pull/2144>`_
  [@WinnyTroy]
- Add management command to remove columns from submission XML
  `PR #2143 <https://github.com/onaio/onadata/pull/2143>`_
  [@DavisRayM]
- Bump ona-oidc version from v0.0.6 to v0.0.7
  `PR #2154 <https://github.com/onaio/onadata/pull/2154>`_
  [@DavisRayM]
- Generate XForm headers in CSV exports for XForms without submissions
  `PR #2137 <https://github.com/onaio/onadata/pull/2137>`_
  [@WinnyTroy]
- Query optimizations for the Briefcase viewset
  `PR #2142 <https://github.com/onaio/onadata/pull/2142>`_
  [@DavisRayM]

v2.5.9(2021-08-27)
------------------

- Ensure exports are re-generated on submission delete
  `PR #2132 <https://github.com/onaio/onadata/pull/2132>`_
  [@DavisRayM]
- Update validation checks that are run on XForm titles
  `PR #2135 <https://github.com/onaio/onadata/pull/2135>`_
  [@WinnyTroy]
- Ensure Pagination and sorting are implemented on the data endpoint
  `PR #2113 <https://github.com/onaio/onadata/pull/2113>`_
  [@WinnyTroy]
- Ensure internal routing is supported on the onadata-uwsgi docker image
  `PR #2134 <https://github.com/onaio/onadata/pull/2134>`_
  [@DavisRayM]
- Remove namespace attribute from returned XML if present
  `PR #2139 <https://github.com/onaio/onadata/pull/2139>`_
  [@DavisRayM]
- Ensure incomplete submissions are not returned on the Briefcase API
  `PR #2140 <https://github.com/onaio/onadata/pull/2140>`_
  [@DavisRayM]

v2.5.8(2021-07-29)
------------------

- Add retrieve_org_or_project_list management command
  `PR #2098 <https://github.com/onaio/onadata/pull/2098>`_
  [@DavisRayM]
- Open ID - Add name claim splitting functionality
  `PR #2109 <https://github.com/onaio/onadata/pull/2109>`_
  [@DavisRayM]
- Add metadata fields present in the JSON response to the XML response
  `PR #2114 <https://github.com/onaio/onadata/pull/2114>`_
  [@DavisRayM]
- Replace internal OpenID Connect tools for `ona-oidc <https://github.com/onaio/ona-oidc>`_
  `PR #2096 <https://github.com/onaio/onadata/pull/2096>`_
  [@WinnyTroy]
- Ensure content-disposition header is correctly encoded
  `PR #2116 <https://github.com/onaio/onadata/pull/2116>`_
  [@DavisRayM]
- Add enketo encryption namespaces
  `PR #2122 <https://github.com/onaio/onadata/pull/2122>`_
  [@denniswambua]
- Add sumission review docs to main index file
  `PR #2123 <https://github.com/onaio/onadata/pull/2123>`_
  [@WinnyTroy]
- Withdraw user email from user activity metric data
  `PR #2124 <https://github.com/onaio/onadata/pull/2124>`_
  [@WinnyTroy]
- Add signals that send out emails for accounts that are in-active
  `PR #2127 <https://github.com/onaio/onadata/pull/2127>`_
  [@DavisRayM]

v2.5.7(2021-06-14)
------------------

- Update data endpoint documentation
  `PR #2100 <https://github.com/onaio/onadata/pull/2100>`_
  [@WinnyTroy]
- Add service_health view function
  `PR #2097 <https://github.com/onaio/onadata/pull/2097>`_
  [@DavisRayM]
- Add CI Test Github Actions workflow
  `PR #2102 <https://github.com/onaio/onadata/pull/2102>`_
  [@DavisRayM]

v2.5.6(2021-06-02)
------------------

- Expose ability to delete a subset or all submissions from the data endpoint
  `PR #2076 <https://github.com/onaio/onadata/pull/2076>`_
  [@WinnyTroy]
- Tableau WDC media file urls enhancement
  `PR #2074 <https://github.com/onaio/onadata/pull/2074>`_
  [@WinnyTroy]
- Add the default authentication classes to the export viewset
  `PR #2023 <https://github.com/onaio/onadata/pull/2023>`_
  [@DavisRayM]
- Update requirements
  `PR #2070 <https://github.com/onaio/onadata/pull/2070>`_
  [@DavisRayM]
- Check if user is an AnonymousUser before trying to retrieve their project role
  `PR #2084 <https://github.com/onaio/onadata/pull/2084>`_
  [@DavisRayM]
- Add optional `flow_title` field to the TextItService
  `PR #2086 <https://github.com/onaio/onadata/pull/2086>`_
  [@DavisRayM]
- Update onadata-uwsgi docker file
  `PR #2087 <https://github.com/onaio/onadata/pull/2087>`_
  [@DavisRayM]
- Expound on field query param for the data json format and geojson format
  `PR #2085 <https://github.com/onaio/onadata/pull/2085>`_
  [@WinnyTroy]
- Add `error_message` field to the Export serializer
  `PR #2094 <https://github.com/onaio/onadata/pull/2094>`_
  [@DavisRayM]

v2.5.5(2021-05-17)
------------------

- Add documentation for the messaging endpoint
  `PR #2026 <https://github.com/onaio/onadata/pull/2026>`_
  [@DavisRayM]
- Fix submission deletion endpoint error
  `PR #2060 <https://github.com/onaio/onadata/pull/2060>`_
  [@DavisRayM]
- Add review date column on data exports
  `PR #2057 <https://github.com/onaio/onadata/pull/2057>`_
  [@DavisRayM]
- Ignore accepted renderer & media type for the export async endpoint
  `PR #2027 <https://github.com/onaio/onadata/pull/2027>`_
  [@denniswambua]
- Project - XForm shared status sync changes
  `PR #2049 <https://github.com/onaio/onadata/pull/2049>`_
  [@DavisRayM]
- Ensure project owners are able to view all their collaborators from the project list
  `PR #2073 <https://github.com/onaio/onadata/pull/2073>`_
  [@DavisRayM]
- Add pagination for the messaging endpoint
  `PR #2068 <https://github.com/onaio/onadata/pull/2068>`_
  [@DavisRayM]
- Remove #text element from XML responses
  `PR #2079 <https://github.com/onaio/onadata/pull/2079>`_
  [@DavisRayM]
- Track users who initiate CSV imports
  `PR #2078 <https://github.com/onaio/onadata/pull/2078>`_
  [@DavisRayM]
- Set status to imported_via_csv for CSV Imported submissions
  `PR #2077 <https://github.com/onaio/onadata/pull/2077>`_
  [@DavisRayM]

v2.5.4(2021-04-23)
------------------

- Add review date
  `PR #2044 <https://github.com/onaio/onadata/pull/2044>`_
  [@WinnyTroy]
- Add support for sort and handle streaming of empty datasets on XML Responses
  `PR #2039 <https://github.com/onaio/onadata/pull/2039>`_
  [@DavisRayM]
- Ensure that the CSV Import status is updated on failed import
  `PR #2046 <https://github.com/onaio/onadata/pull/2046>`_
  [@DavisRayM]
- Update Django version to the latest 2.2.* version
  `PR #2047 <https://github.com/onaio/onadata/pull/2047>`_
  [@DavisRayM]

v2.5.3(2021-03-23)
------------------

- Add github workflow to build an AWS ECR image
  `PR #2034 <https://github.com/onaio/onadata/pull/2034>`_
  [@DavisRayM]
- Publish arm64 Docker Image
  `PR #2042 <https://github.com/onaio/onadata/pull/2042>`_
  [@morrismukiri]
- Lockout IP Changes
  `PR #2040 <https://github.com/onaio/onadata/pull/2040>`_
  [@DavisRayM]

v2.5.2(2021-03-10)
------------------

- Fix "Different root node name" issue
  `PR #2029 <https://github.com/onaio/onadata/pull/2029>`_
  [@DavisRayM]
- Update PyXForm dependency to v1.4.0
  `PR #2031 <https://github.com/onaio/onadata/pull/2031>`_
  [@DavisRayM]

v2.5.1(2021-02-23)
------------------

- Use master database when updating an XForms Submission Count
  `PR #2002 <https://github.com/onaio/onadata/pull/2002>`_
  [@DavisRayM]
- Lockout users based on specific IPs instead of username
  `PR #1978 <https://github.com/onaio/onadata/pull/1978>`_
  [@DavisRayM]
- Add pagination & xml support to the data list endpoint
  `PR #2005 <https://github.com/onaio/onadata/pull/2005>`_
  [@DavisRayM]
- Paginate data list responses after a configurable threshold
  `PR #2010 <https://github.com/onaio/onadata/pull/2010>`_
  [@DavisRayM]
- Trigger error on url in xform title
  `PR #2007 <https://github.com/onaio/onadata/pull/2007>`_
  [@ivermac]
- Check if XForm is a MergedXForm and merge field choices if it is(a MergedXForm)
  `PR #2011 <https://github.com/onaio/onadata/pull/2011>`_
  [@FrankApiyo]
- Support query by date_modified field *
  `PR #2009 <https://github.com/onaio/onadata/pull/2009>`_
  [@DavisRayM]
- Capture attachment file names whose name exceeds 100 chars
  `PR #2003 <https://github.com/onaio/onadata/pull/2003>`_
  [@WinnyTroy]
- Merge select one and select multiple options at MergedXform creation
  `PR #2015 <https://github.com/onaio/onadata/pull/2015>`_
  [@FrankApiyo]
- Use language parameter to create exports
  `PR #2014 <https://github.com/onaio/onadata/pull/2014>`_
  [@FrankApiyo]
- Fix Charts endpoint JSON response not rendering
  `PR #2022 <https://github.com/onaio/onadata/pull/2022>`_
  [@DavisRayM]

v2.5.0(2021-01-21)
------------------

- Clear cache and refresh user profile on email verification
  `PR #1970 <https://github.com/onaio/onadata/pull/1970>`_
  [@DavisRayM]
- Add timestamp filter for the Messaging Viewset
  `PR #1973 <https://github.com/onaio/onadata/pull/1973>`_
  [@DavisRayM]
- Introduce Tableau v2
  `PR #1910 <https://github.com/onaio/onadata/pull/1910>`_
  [@WinnyTroy]
- Handle TypeError raised when `current_count` value is None
  `PR #1980 <https://github.com/onaio/onadata/pull/1980>`_
  [@DavisRayM]
- Add pagination headers to the paginated DataViewSet response
  `PR #1977 <https://github.com/onaio/onadata/pull/1977>`_
  [@DavisRayM]
- Add support for querying a column with multiple conditions
  `PR #1981 <https://github.com/onaio/onadata/pull/1981>`_
  [@DavisRayM]
- Retrieve user profile using case insensitive username filter
  `PR #1988 <https://github.com/onaio/onadata/pull/1988>`_
  [@DavisRayM]
- validate input fields on put form endpoint requests
  `PR #1991 <https://github.com/onaio/onadata/pull/1991>`_
  [@ivermac]
- Update Tableau Documentation
  `PR #1989 <https://github.com/onaio/onadata/pull/1989>`_
  [@WinnyTroy]
- sanitize input recieved by media endpoint
  `PR #1997 <https://github.com/onaio/onadata/pull/1997>`_
  [@ivermac]

v2.4.9(2020-12-17)
------------------

- Update submission metrics collection
  `PR #1895 <https://github.com/onaio/onadata/pull/1895>`_
  [@WinnyTroy]
- XForm and Data ViewSet updates
  `PR #1971 <https://github.com/onaio/onadata/pull/1971>`_
  [@DavisRayM]

v2.4.8(2020-12-14)
------------------

- Fix failing URL upload test
  `PR #1954 <https://github.com/onaio/onadata/pull/1954>`_
  [@DavisRayM]
- Add enketo-preview url routed to PreviewXFormListViewSet
  `PR #1953 <https://github.com/onaio/onadata/pull/1953>`_
  [@FrankApiyo]
- Data viewset retrieval optimisations
  `PR #1966 <https://github.com/onaio/onadata/pull/1966>`_
  [@DavisRayM]
- Update "onadata-uwsgi" docker file
  `PR #1956 <https://github.com/onaio/onadata/pull/1956>`_
  [@DavisRayM]

v2.4.7(2020-11-16)
------------------

- Change Instance Webhooks to be fully asynchronous
  `PR #1949 <https://github.com/onaio/onadata/pull/1949>`_
  [@DavisRayM]

2.4.6(2020-11-10)
-----------------

- Ensure project permissions are upgraded on project transfer
  `PR #1932 <https://github.com/onaio/onadata/pull/1905>`_
  [@DavisRayM]
- Check submission encryption status before Instance creation
  `PR #1938 <https://github.com/onaio/onadata/pull/1938>`_
  [@DavisRayM]
- Downgrade celery requirement
  `PR #1942 <https://github.com/onaio/onadata/pull/1942>`_
  [@DavisRayM]
- Dockerfile updates
  `PR #1937 <https://github.com/onaio/onadata/pull/1937>`_
  [@DavisRayM]

v2.4.5(2020-10-23)
------------------

- Update Requirements
  `PR #1905 <https://github.com/onaio/onadata/pull/1905>`_
  [@DavisRayM]

v2.4.4(2020-10-15)
------------------

- Re-set project cache using up-to-date project object
  `PR #1927 <https://github.com/onaio/onadata/pull/1927>`_
  [@DavisRayM]

v2.4.3(2020-10-12)
------------------

- Project Viewset: Caching refactor
  `PR #1902 <https://github.com/onaio/onadata/pull/1902>`_
  [@DavisRayM]
- Ensure only select_multiple questions are flattened into one column
  `PR #1912 <https://github.com/onaio/onadata/pull/1912>`_
  [@DavisRayM]
- Handle replication lag when authenticating with a Bearer Token
  `PR #1922 <https://github.com/onaio/onadata/pull/1922>`_
  [@DavisRayM]

v2.4.2(2020-09-21)
------------------

- CSV Import: Handle re-importing of select_multiple questions
  `PR #1852 <https://github.com/onaio/onadata/pull/1852>`_
  [@DavisRayM]
- Limit message payload sizes
  `PR #1893 <https://github.com/onaio/onadata/pull/1893>`_
  [@DavisRayM]
- Main API view updates
  `PR #1900 <https://github.com/onaio/onadata/pull/1900>`_
  [@DavisRayM]

v2.4.1(2020-09-03)
------------------

- Fix enketo edit link generation
  `PR #1887 <https://github.com/onaio/onadata/pull/1887>`_
  [@DavisRayM]

v2.4.0(2020-09-01)
------------------

- Initial support for tracking submissions with Segment
  `PR #1872 <https://github.com/onaio/onadata/pull/1872>`_
  [@DavisRayM]
- Add caching to the organization profile viewset
  `PR #1876 <https://github.com/onaio/onadata/pull/1876>`_
  [@FrankApiyo]
- Include support for repeat groups in the Tableau-Onadata integration
  `PR #1845 <https://github.com/onaio/onadata/pull/1845>`_
  [@WinnyTroy]
- Enketo intergration updates
  `PR #1857 <https://github.com/onaio/onadata/pull/1845>`_
  [@WinnyTroy]
- Unpack GPS data into separate columns for altitude, precision, latitude and longitude
  `PR #1880 <https://github.com/onaio/onadata/pull/1880>`_
  [@WinnyTroy]

v2.3.8(2020-08-25)
------------------

- Fix an issue where project endpoint cache would stay stale on Project Update
  `PR #1874 <https://github.com/onaio/onadata/pull/1847>`_
  [@FrankApiyo]
- Add support for email:password login on the main views
  `PR #1878 <https://github.com/onaio/onadata/pull/1878>`_
  [@DavisRayM]

v2.3.7(2020-08-11)
------------------

- Add a way to elongate `ODKToken` expiry data *
  `PR #1847 <https://github.com/onaio/onadata/pull/1847>`_
  [@DavisRayM]
- Set the correct root node for created submissions
  `PR #1853 <https://github.com/onaio/onadata/pull/1853>`_
  [@DavisRayM]
- Ensure only XForm admins & managers can review submissions
  `PR #1864 <https://github.com/onaio/onadata/pull/1864>`_
  [@DavisRayM]
- Stop duplication of RapidPro submissions on edit
  `PR #1869 <https://github.com/onaio/onadata/pull/1869>`_
  [@DavisRayM]

v2.3.6(2020-07-29)
------------------

- Return FLOIP data for Merged Datasets*
  `PR #1773 <https://github.com/onaio/onadata/pull/1773>`_
  [@DavisRayM]
- Add deletion suffix to a Users email upon soft deletion
  `PR #1844 <https://github.com/onaio/onadata/pull/1844>`_
  [@WinnyTroy]
- Add more flexible MQTT Topics
  `PR #1850 <https://github.com/onaio/onadata/pull/1850>`_
  [@lincmba]
- Include support for `select_multiple` questions on Tableau connector
  `PR #1835 <https://github.com/onaio/onadata/pull/1850>`_
  [@WinnyTroy]

v2.3.5(2020-06-18)
------------------

- Introduced caching for UserProfile objects
  `PR #1823 <https://github.com/onaio/onadata/pull/1823>`_
  [@WinnyTroy]
- Send CRUD notifications for Forms, Submissions and SubmissionReviews
  `PR #1793 <https://github.com/onaio/onadata/pull/1793>`_
  [@lincmba]
- Set enketo cookie `__enketo_meta_username` on login
  `PR #1834 <https://github.com/onaio/onadata/pull/1834>`_
  [@FrankApiyo]

v2.3.4(2020-06-15)
------------------

- Use last name as first name if not present in OpenID Connect identification token
  `PR #1831 <https://github.com/onaio/onadata/pull/1831>`_
  [@DavisRayM]

v2.3.3(2020-05-19)
------------------

- Fix an issue where file attachments/uploads were automatically soft-deleted
  `PR #1816 <https://github.com/onaio/onadata/pull/1816>`_
  [@DavisRayM]
- Cache projects after creation and retrieve the project from cache in subsequent requests
  `PR #1819 <https://github.com/onaio/onadata/pull/1819>`_
  [@KipSigei]
- Fix an issue where anonymous submissions from Enketo would fail
  `PR #1825 <https://github.com/onaio/onadata/pull/1825>`_
  [@WinnyTroy]
- Add a management command that deletes users
  `PR #1717 <https://github.com/onaio/onadata/pull/1717>`_
  [@WinnyTroy]
- Ensure that authenticated users can only submit to forms they have access to
  `PR #1804 <https://https://github.com/onaio/onadata/pull/1804>`_
  [@DavisRayM]
- Add support for Tableau v2
  `PR #1820 <https://github.com/onaio/onadata/pull/1820>`_
  [@WinnyTroy]
- Add setting to optional turn off creation of public projects & xforms
  `PR #1829 <https://github.com/onaio/onadata/pull/1829>`_
  [@DavisRayM]

v2.3.2(2020-05-05)
------------------

- Update google sheets connection when data is updated or deleted
  `PR #1808 <https://github.com/onaio/onadata/pull/1808>`_
  [@KipSigei]
- Fix errors encountered when utilizing a master-replica database setup
  `PR #1813 <https://github.com/onaio/onadata/pull/1813>`_
  [@DavisRayM]

v2.3.1(2020-04-14)
------------------

- Use master database when fetching external export metadata information
  `PR #1760 <https://github.com/onaio/onadata/pull/1760>`_
  [@WinnyTroy]
- Add support for latest RapidPro webhook posts
  `PR #1807 <https://github.com/onaio/onadata/pull/1807>`_
  [@DavisRayM]
- Handle dynamic choice names while generating SAV exports
  `PR #1806 <https://github.com/onaio/onadata/pull/1806>`_
  [@DavisRayM]

v2.3.0(2020-04-07)*
-------------------

- Set deletied_by field when deleting XForms asynchronously
  `PR #1798 <https://github.com/onaio/onadata/pull/1798>`_
  [@DavisRayM]
- Add and utilize consistent enketo URLS
  `PR #1775 <https://github.com/onaio/onadata/pull/1775>`_
  `PR #1799 <https://github.com/onaio/onadata/pull/1775>`_
  [@DavisRayM]
- Invalidate sessions on password change
  `PR #1783 <https://github.com/onaio/onadata/pull/1783>`_
  [@DavisRayM]
- Update dependencies
  `PR #1788 <https://github.com/onaio/onadata/pull/1788>`_
  [@DavisRayM]
- Update PyXForm to v1.1.0
  `PR #1796 <https://github.com/onaio/onadata/pull/1796>`_
  [@DavisRayM]

v2.2.1 (2020-02-20)*
-------------------

Bug fixes and changes
#####################
- Upgrade pyxform to v0.15.1
  `PR #1722 <https://github.com/onaio/onadata/pull/1722>`_
  [@DavisRayM]

- Add ability to soft-delete attachments
  `PR #1698 <https://github.com/onaio/onadata/pull/1698>`_
  [@WinnyTroy]

- Update requirement files
  `PR #1785 <https://github.com/onaio/onadata/pull/1785>`_
  [@DavisRayM]

v2.2.0 (2020-02-12)*
___________________

Bug fixes and changes
#####################
- Set X-Frame-Options-Middleware
  `PR #1766 <https://github.com/onaio/onadata/pull/1766>`_
  [@WinnyTroy]

- Handle error thrown by urllib
  `PR #1765 <https://github.com/onaio/onadata/pull/1765>`_
  [@DavisRayM]

- Allow the $or filter to accept null values
  `PR #1749 <https://github.com/onaio/onadata/pull/1749>`_
  [@DavisRayM]

- Upgrade to Django v2.2
  `PR #1770 <https://github.com/onaio/onadata/pull/1770>`_
  [@DavisRayM]

v2.1.2 (2020-01-09)
___________________

Bug fixes and changes
#####################

- Enforce case-insensitivity for the username when making a submission
  `PR #1762 <https://github.com/onaio/onadata/pull/1762>`_
  [@DavisRayM]

- Fix an issue caused by Owners of organizations lacking permissions to the Organization User Profile
  `PR #1757 <https://github.com/onaio/onadata/pull/1757>`_
  [@DavisRayM]

- Enforce datatype constraints on CSV Imports
  `PR #1716 <https://github.com/onaio/onadata/pull/1716>`_
  [@DavisRayM]

v2.1.1 (2020-01-08)*
___________________

Bug fixes and changes
#####################

- Add contribution guideline, issue template and pull request template
  `PR #1750 <https://github.com/onaio/onadata/pull/1750>`_
  [@DavisRayM]

- Properly handle spaces within CSV usernames while sharing project
  `PR #1741 <https://github.com/onaio/onadata/pull/1741>`_
  [@DavisRayM]

- Allow null values on the database level for the public_key field in the XForm model
  `PR #1740 <https://github.com/onaio/onadata/pull/1740>`_
  [@DavisRayM]

- Fix issue where the /orgs endpoint would return duplicate member names
  `PR #1752 <https://github.com/onaio/onadata/pull/1752>`_
  [@ukanga]

- Allow any user to submit to a form when require_authentication is False
  `PR #1753 <https://github.com/onaio/onadata/pull/1753>`_
  [@FrankApiyo]

- Only return projects tied to an Active user
  `PR #1732 <https://github.com/onaio/onadata/pull/1732>`_
  [@FrankApiyo]

v2.1.0 (2019-12-06)*
-------------------

New Features
############

- Add ODKToken model and authentication
  `PR #1705 <https://github.com/onaio/onadata/pull/1705>`_
  `PR #1707 <https://github.com/onaio/onadata/pull/1707>`_
  `PR #1712 <https://github.com/onaio/onadata/pull/1712>`_
  [@DavisRayM]

- Add ability to share a project to multiple users
  `PR #1704 <https://github.com/onaio/onadata/pull/1704>`_
  [@DavisRayM]

- Add OpenID Connect functionality
  `PR #1706 <https://github.com/onaio/onadata/pull/1706>`_
  `PR #1727 <https://github.com/onaio/onadata/pull/1727>`_
  [@ivermac , @DavisRayM]

- Add ability to encrypt forms after creation
  `PR #1708 <https://github.com/onaio/onadata/pull/1708>`_
  [@DavisRayM]

- Add a way to deactivate organizations by default on create
  `PR #1733 <https://github.com/onaio/onadata/pull/1733>`_
  [@DavisRayM]

Bug fixes and changes
#####################

- Fix form level permission restrictions on search
  `PR #1691 <https://github.com/onaio/onadata/pull/1691>`_
  [@lincmba]

- Validate auth user username before creating Registration Profile
  `PR #1680 <https://github.com/onaio/onadata/pull/1680>`_
  [@WinnyTroy]

- Modify flow results response endpoints response formatting
  `PR #1695 <https://github.com/onaio/onadata/pull/1695>`_
  [@DavisRayM]

- Use the master database when calling notification backends
  `PR #1703 <https://github.com/onaio/onadata/pull/1703>`_
  [@DavisRayM]

- Fix MemCachedLengthError when locking out users
  `PR #1713 <https://github.com/onaio/onadata/pull/1713>`_
  [@DavisRayM]

- Return non digit XForm versions
  `PR #1728 <https://github.com/onaio/onadata/pull/1728>`_
  [@DavisRayM]

- Stop lower casing usernames when retrieving users through XFormListViewSet
  `PR #1738 <https://github.com/onaio/onadata/pull/1738>`_
  [@DavisRayM]

- Return members of the Owner team on the /orgs endpoint
  `PR #1734 <https://github.com/onaio/onadata/pull/1734>`_
  [@DavisRayM]

2.0.11 (2019-09-19)
-------------------
- Send email only once in a lockout session
  `Issue #1687 <https://github.com/onaio/onadata/pull/1687>`_
  [@ukanga]

- Ignore ODK APIs on lockout session checks
  `Issue #1688 <https://github.com/onaio/onadata/pull/1688>`_
  [@ukanga]

2.0.10 (2019-09-04)
-------------------
- Include create model mixin to the Connect Viewset
  `PR #1683 <https://github.com/onaio/onadata/pull/1683>`_
  [@WinnyTroy]


2.0.9 (2019-09-03)
--------------------
- Submission Review fails when payload is used
  `PR #1623 <https://github.com/onaio/onadata/issues/1623>`_
  [@lincmba, @WinnyTroy]

- Only use type, name and label columns when merging forms
  `PR #1587 <https://github.com/onaio/onadata/issues/1587>`_
  [@WinnyTroy]


2.0.8 (2019-08-21)
-------------------
- Include media-type filter on media endpoint
  `PR #1644 <https://github.com/onaio/onadata/issues/1644>`_
  [@WinnyTroy]

- Create count endpoint to get total number of attachments in media enpoint
  `PR #1665 <https://github.com/onaio/onadata/pull/1665>`_
  [@RayceeM]

- Set rate limits on change password attempts
  `PR #1675 <https://github.com/onaio/onadata/issues/1675>`_
  [@RayceeM]

- Override django inbuilt password reset token generation
  `PR #1651 <https://github.com/onaio/onadata/issues/1651>`_
  [@WinnyTroy]

- Switch email headers attributes for user verification emails
  `PR #1667 <https://github.com/onaio/onadata/issues/1667>`_
  [@WinnyTroy]


2.0.7 (2019-07-24)
-------------------
- Fix maximum recursion depth error on caching login attempts
  `PR #1661 <https://github.com/onaio/onadata/issues/1661>`_
  [@ukanga]


2.0.6 (2019-07-17)
-------------------
- Handle negative number strings to number values correctly
  `PR #1641 <https://github.com/onaio/onadata/issues/1641>`_
  [@WinnyTroy]

- Fix MemcachedKeyCharacterError error
  `PR #1653 <https://github.com/onaio/onadata/issues/1653>`_
  [@ukanga]


2.0.5 (2019-07-15)
-------------------
- Replace load_class with Django's import_string function
  `PR #1636 <https://github.com/onaio/onadata/issues/1636>`_
  [@p-netm]

- Set deleted_by user on submission deletions.
  `PR #1640 <https://github.com/onaio/onadata/issues/1640>`_
  [@WinnyTroy]

- Handle OperationalError exceptions due to canceling statement due to conflicts
  `PR #906 <https://github.com/onaio/onadata/issues/906>`_
  [@WinnyTroy]

- Prevent KeyError exceptions on missing labels for SPSS exports
  `PR #1629 <https://github.com/onaio/onadata/issues/1629>`_
  [@WinnyTroy]

- Add attachment type filter on attachments endpoint
  `PR #1644 <https://github.com/onaio/onadata/issues/1644>`_
  [@WinnyTroy]


2.0.4 (2019-06-13)
-------------------
- Only convert to string sav_writer values.
  `PR #1621 <https://github.com/onaio/onadata/pull/1621>`_
  [@lincmba]

- Rate-Limit login attempts
  `PR #1622 <https://github.com/onaio/onadata/pull/1622>`_
  [@lincmba]

- Allow blank notes in reviewing Approved/Pending submissions
  `Fixes #1623 <https://github.com/onaio/onadata/issues/1623>`_
  [@lincmba]

- Fix TypeError on getting async csv import status
  `Fixes #1624 <https://github.com/onaio/onadata/issues/1624>`_
  [@lincmba]


2.0.3 (2019-06-06)
-------------------
- Get rid of _async keyword on Parsed Instance save() method
  `Fixes #1615 <https://github.com/onaio/onadata/pull/1618>`_
  [@lincmba]

- Pin temptoken authentication to master database
  `Fixes #1616 <https://github.com/onaio/onadata/pull/1617>`_
  [@lincmba]


2.0.2 (2019-05-30)
-------------------
- Rename variables whose name is async
  `Fixes #1608 <https://github.com/onaio/onadata/issues/1606>`_
  [@ivermac ]

- Process uid as string not binary
  `Fixes #1610 <https://github.com/onaio/onadata/issues/1610>`_
  [@lincmba ]



2.0.1 (2019-05-28)
-------------------
- Remove message attribute from Exceptions
  `Fixes #1609 <https://github.com/onaio/onadata/issues/1609>`_
  [@lincmba]


2.0.0 (2019-05-24)
-------------------
- Handle errors in custom renderers.
  `Fixes #1598 <https://github.com/onaio/onadata/issues/1598>`_
  [@lincmba]

- Check report_xform permission on enketo URL requests
  `PR #1602 <https://github.com/onaio/onadata/pull/1602>`_
  [@ukanga]

- Upgrade to django 2.0
  `PR #1559 <https://github.com/onaio/onadata/pull/1559>`_
  [@bmarika, @lincmba]

1.19.4 (2019-04-08)
-------------------
- Expose submissions URL to Enketo.
  `Pull #1526 <https://github.com/onaio/onadata/pull/1526>`_
  [@WinnyTroy and @lincmba]

- Load one image at a time in classic photo view.
  `Fix #1560 <https://github.com/onaio/onadata/issues/1560>`_
  [@lincmba]

- Add transferproject command to transfer project between users.
  `Issue #1491 <https://github.com/onaio/onadata/issues/1491>`_
  [@bmarika]

- Add MetaData.submission_review() function for submission reviews metadata.
  `Fix #1585 <https://github.com/onaio/onadata/issues/1585>`_
  [@lincmba]

- Fixes on ZIP_REPORT_ATTACHMENT_LIMIT
  `Fix #1592 <https://github.com/onaio/onadata/issues/1592>`_
  [@lincmba]

- Fix unicode TypeError on publishing text_xls_form strings.
  `Fix #1593 <https://github.com/onaio/onadata/issues/1593>`_
  [@ukanga]


1.19.3 (2019-03-08)
-----------------------
- Convert excel date format to csv format
  `Fixes #1577 <https://github.com/onaio/onadata/issues/1577>`_
  [@lincmba]

1.19.2 (2019-02-28)
-----------------------
- Optimize attachment query by removing sort and count
  `PR #1578 <https://github.com/onaio/onadata/pull/1578>`_
  [@ukanga]

1.19.1 (2019-02-26)
-----------------------

- Fix TypeError on change_password when format is supplied on URL.
  `PR #1572 <https://github.com/onaio/onadata/pull/1572>`_
  [@bmarika]

1.19.0 (2019-02-21)
-----------------------

- Fix Data Upload Failing
  `Fixes #1561 <https://github.com/onaio/onadata/issues/1561>`_
  [@lincmba]

- Upgrade to pyxform version 0.13.1
  `PR #1570 <https://github.com/onaio/onadata/pull/1570/files>`_
  [@ukanga]

1.18.1 (2019-02-07)
-----------------------

- Pick passed format or default to json in GenericRelatedField serializer
  `PR #1558 <https://github.com/onaio/onadata/pull/1558>`_
  [lincmba]

1.18.0 (2019-01-24)
-----------------------

- Update to pyxform 0.12.2, performance regression fix.
  `Fixes https://github.com/XLSForm/pyxform/issues/247 <https://github.com/XLSForm/pyxform/issues/247>`_
  [ukanga]

- Update projects endpoint API documentation.
  `Fixes #1520 <https://github.com/onaio/onadata/issues/1520>`_
  [lincmba]

- Fix improperly configured URL exception.
  `Fixes #1518 <https://github.com/onaio/onadata/issues/1518>`_
  [lincmba]

- Fix Wrong HTTP method on the project share end point
  `Fixes #1520 <https://github.com/onaio/onadata/issues/1520>`_
  [lincmba]

- Fix files endpoint thumbnail not working for large png images
  `Fixes #1509 <https://github.com/onaio/onadata/issues/1509>`_
  [lincmba]

- Fix recreating the same dataview
  `Fixes #1498 <https://github.com/onaio/onadata/issues/1498>`_
  [lincmba]

- Make sure that when a project is deleted all forms are deleted
  `Fixes #1494 <https://github.com/onaio/onadata/issues/1494>`_
  [bmarika]

- Return better error messages on invalid csv/xls imports
  `Fixes #987 <https://github.com/onaio/onadata/issues/987>`_
  [lincmba]

- Filter media attachments exports
  `Fixes #1028 <https://github.com/onaio/onadata/issues/1028>`_
  [lincmba]

- Remove empty optional fields in formList
  `Fixes #1519 <https://github.com/onaio/onadata/issues/1519>`_
  [lincmba]

- Fix failing bulk csv edits
  `Fixes #1540 <https://github.com/onaio/onadata/issues/1540>`_
  [lincmba]

- Fix TypeError at /api/v1/forms/[pk]/export_async.json
  `Fixes #999 <https://github.com/onaio/onadata/issues/999>`_
  [lincmba]

- Handle DataError during XForms submission
  `Fixes #949 <https://github.com/onaio/onadata/issues/949>`_
  [bmarika]

- Escape apostrophes in SQL queries
  `Fixes #1525 <https://github.com/onaio/onadata/issues/1525>`_
  [bmarika]

- Upgrade kombu
  `PR #1529 <https://github.com/onaio/onadata/pull/1529>`_
  [lincmba]

1.17.0 (2018-12-19)
-------------------

- Fix external Choices with number names
  `Fixes #1485 <https://github.com/onaio/onadata/issues/1485>`_
  [lincmba]

- Remove link expiration message on verification email
  `Fixes #1489 <https://github.com/onaio/onadata/issues/1489>`_
  [lincmba]

- Only generate hash for linked datasets
  `Fixes #1411 <https://github.com/onaio/onadata/issues/1411>`_
  [lincmba]

- Fix merged dataset with deleted parent
  `Fixes #1511 <https://github.com/onaio/onadata/issues/1511>`_
  [lincmba]

- Update/upgrade packages
  `PR 1522 <https://github.com/onaio/onadata/pull/1522>`_
  [lincmba, ukanga]

1.16.0 (2018-12-06)
-------------------

- Fix order extra columns in multiple select exports.
  `Fixes #873 <https://github.com/onaio/onadata/issues/873>`_
  [lincmba]

- Update user roles according to xform meta permissions provided.
  `Fixes #1479 <https://github.com/onaio/onadata/issues/1479>`_
  [lincmba]

- Performance optimisation - use content_type to determine metadata content_object type.
  `Issue #2475 <https://github.com/onaio/onadata/issues/2475>`_
  [ukanga]

- Excel bulk data import support.
  `Issue #1432 <https://github.com/onaio/onadata/issues/1432>`_
  [lincmba]

- Add submission fields to data exports.
  `Issue #1477 <https://github.com/onaio/onadata/issues/1477>`_
  [kahummer]

- Fix error on deleting xform with long id_string or sms_id_string.
  `Issue #1430 <https://github.com/onaio/onadata/issues/1430>`_
  [lincmba]

- Set Default TEMP_TOKEN_EXPIRY_TIME.
  `Issue #1500 <https://github.com/onaio/onadata/issues/1500>`_
  [lincmba]

1.15.0 (2018-10-10)
-------------------

- Submission Reviews
  `Issue #1428 <https://github.com/onaio/onadata/issues/1428>`_
  [DavisRayM, lincmba, moshthepitt]

- Track password edits.
  `Issue #1454 <https://github.com/onaio/onadata/issues/1453>`_
  [lincmba]

1.14.6 (2018-09-03)
-------------------

- Revert Track password edits.
  `Issue #1456 <https://github.com/onaio/onadata/pull/1456>`_
  [lincmba]


1.14.6 (2018-09-03)
-------------------

- Track password edits.
  `Issue #1456 <https://github.com/onaio/onadata/pull/1456>`_
  [lincmba]

- Enable email verification for accounts created via API,
  `Issue #1442 <https://github.com/onaio/onadata/pull/1442>`_
  [ivermac]

- Raise Validation Error when merging forms if there is a PyXFormError
  exception raised.
  `Issue #1153 <https://github.com/onaio/onadata/issues/1153>`_
  [ukanga]

- Update requirements/s3.pip
  `Issue #1465 <https://github.com/onaio/onadata/pull/1465>`_
  [ukanga]


1.14.5 (2018-08-15)
-------------------

- Fix Image resize() function to use file object directly.
  `Issue #1439 <https://github.com/onaio/onadata/pull/1439>`_
  [wambere]

- CSV upload updates
  `Issue #1444 <https://github.com/onaio/onadata/pull/1444>`_
  [ukanga]

- Updated/upgraded packages


1.14.4 (2018-06-21)
-------------------

- Support exporting labels for selects in the data.
  `Issue 1427 <https://github.com/onaio/onadata/issues/1427>`_
  [ukanga]

- Handle UnreadablePostError exception in submissions..
  `Issue 847 <https://github.com/onaio/onadata/issues/847>`_
  [ukanga]

- Support download of CSV XLSForm,
  `Commit 4abd30d <https://github.com/onaio/onadata/commit/4abd30d851512e1e8ab03a350f1869ebcbb4b9bf>`_
  [ukanga]

1.14.3 (2018-05-30)
-------------------

- Support value_select_multiples option in flat CSV, support binary_select_multiples option in API exports.
  `Issue 1409 <https://github.com/onaio/onadata/issues/1409>`_
  [ukanga]

- Check the value of the variable remove when sharing a project with team or
  collaborators, and only remove if value is true
  `Issue 1415 <https://github.com/onaio/onadata/pull/1415>`_
  [wambere]

- Fix TypeError on SPPS Exports with external choices.
  `Issue 1410 <https://github.com/onaio/onadata/issues/1410>`_
  [ukanga]

- Generate XForm hash after every XML change has been applied.
  `Issue 1417 <https://github.com/onaio/onadata/issues/1417>`_
  [ukanga]

- Add api/v1/profiles/[username]/monthly_submissions endpoint.
  `Issue 1423 <https://github.com/onaio/onadata/pull/1423>`_
  [wambere]

- Show metadata only to the owner
  `Issue 1416 <https://github.com/onaio/onadata/issues/1416>`_
  [ukanga]

- Return flow results response timestamp in rfc3339 format explicitly
  `Issue 1420 <https://github.com/onaio/onadata/issues/1420>`_
  [ukanga]

1.14.2 (2018-05-14)
--------------------

- Update check_xform_uuid() to only check for non deleted forms
  `Issue 1403 <https://github.com/onaio/onadata/issues/1403>`_
  [ukanga]

- Persist Flow Results Contact ID and Session ID
  `Issue 1398 <https://github.com/onaio/onadata/pull/1398>`_
  [ukanga]

- Include form version in ODK formList endpoint
  `Issue 1195 <https://github.com/onaio/onadata/issues/1195>`_
  [ukanga]

- Reorder how attachments are saved
  `Issue 961 <https://github.com/onaio/onadata/issues/961>`_
  [wambere]

1.14.1 (2018-05-07)
--------------------

- Fix decimal filter for dataview
  `Issue 1393 <https://github.com/onaio/onadata/pull/1393>`_
  [wambere]

1.14.0 (2018-05-03)
--------------------

- Python 3 support
  `Issue 1295 <https://github.com/onaio/onadata/pull/1295>`_
  [moshthepitt, pld, wambere]

- Add TLS support to messaging
  `Issue 1366 <https://github.com/onaio/onadata/pull/1366>`_
  [ukanga]

- Add date format to submission time filter for forms
  `Issue 1374 <https://github.com/onaio/onadata/pull/1374>`_
  [wambere]

- Update copyright year to 2018
  `Issue 1376 <https://github.com/onaio/onadata/pull/1376>`_
  [pld]

- Catch IOError when saving osm data
  `Issue 1382 <https://github.com/onaio/onadata/pull/1382>`_
  [wambere]

- Remove deleted dataviews from project page
  `Issue 1383 <https://github.com/onaio/onadata/pull/1383>`_
  [wambere]

- Add deleted by field to projects
  `Issue 1384 <https://github.com/onaio/onadata/pull/1384>`_
  [wambere]

- Add check if user has permission to add a project to a profile
  `Issue 1385 <https://github.com/onaio/onadata/pull/1385>`_
  [ukanga]

- Remove note field from csv export appearing in repeat groups
  `Issue 1388 <https://github.com/onaio/onadata/pull/1388>`_
  [wambere]

- Add created by field to cloned forms
  `Issue 1389 <https://github.com/onaio/onadata/pull/1389>`_
  [wambere]

1.13.2 (2018-04-11)
--------------------

- Bump pyxform version to 0.11.1
  `Issue 1355 <https://github.com/onaio/onadata/pull/1355>`_
  [ukanga]

- Update privacy policy to point to hosted privacy policy, tos, and license
  `Issue 1360 <https://github.com/onaio/onadata/pull/1360>`_
  [pld]

- Use resource_name responses for responses endpoint
  `Issue 1362 <https://github.com/onaio/onadata/pull/1362>`_
  [ukanga]



1.13.1 (2018-04-04)
-------------------

- Refactor JSON streaming on data endpoints and removal of X-Total Header
  `Issue 1290 <https://github.com/onaio/onadata/pull/1290>`_
  [wambere]

- Handle Integrity error on creating a project with the same name
  `Issue 928 <https://github.com/onaio/onadata/issues/928>`_
  [wambere]

- Add OSM tags as fields in Excel, SAV/SPSS, CSV zipped exports
  `Issue 1182 <https://github.com/onaio/onadata/issues/1182>`_
  [wambere]

- Delete filtered datasets linked to a form when deleting a form
  `Issue 964 <https://github.com/onaio/onadata/issues/964>`_
  [wambere]

- Add timestamp to Messaging
  `Issue 1332 <https://github.com/onaio/onadata/issues/1332>`_
  [moshthepitt]

- Update messaging schema for forms to include metadata of the form.
  `Issue 1331 <https://github.com/onaio/onadata/issues/1331>`_
  [moshthepitt]

- Improve setup.py and dependency management
  `Issue 1330 <https://github.com/onaio/onadata/issues/1330>`_
  [moshthepitt]

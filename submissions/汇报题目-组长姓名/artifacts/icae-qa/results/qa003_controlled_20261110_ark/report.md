# @003 frozen experiment report

Channel: ark; model: GLM-5.3-Flash.
Budget: 80 turns / 2700 seconds per run, 3 repeats per group.

| Group | Scored/planned | Public | Hidden | Enhanced | Overall (hidden+enhanced) |
|---|---:|---:|---:|---:|---:|
| A | 3/3 | 0/18 | 0/24 | 0/54 | 0/78 |
| B | 3/3 | 0/18 | 0/24 | 0/54 | 0/78 |
| C | 3/3 | 1/18 | 1/24 | 2/54 | 3/78 |
| D | 3/3 | 10/18 | 14/24 | 28/54 | 42/78 |
| E | 3/3 | 14/18 | 20/24 | 42/54 | 62/78 |

## Runs and resource use

| Repeat/group | Run ID | Status | Seconds | Input tokens | Output tokens | USD |
|---|---|---|---:|---:|---:|---:|
| 1/D | d74e42e386e040889d9a61bda37452dc | completed | 782.6729837500025 | 61200 | 39550 | 1.6526500000000006 |
| 1/C | bd9b007d983441fa9446d3b5fb1d0d61 | completed | 464.85261562498636 | 34798 | 23804 | 1.0297890000000003 |
| 1/E | 9758a80b7ede4dbaa0d283b43f46f517 | completed | 511.77671241702046 | 81522 | 26926 | 1.2762189999999998 |
| 1/A | 6364314199ee4435956d5a2dd7731d46 | completed | 579.5713894579967 | 54801 | 29855 | 1.342362 |
| 1/B | 97416b4814734eb39a1017cb6bf3036d | completed | 415.76443887501955 | 35997 | 21812 | 0.9326290000000002 |
| 2/A | e24aa7a0be144d419dcc4cc6e4fe8ca5 | completed | 527.4009824169916 | 39347 | 28637 | 1.0929879999999998 |
| 2/C | b5f7c2891c9949cbbadbd4c53854bca9 | completed | 499.4980691669916 | 38114 | 28501 | 1.0706890000000002 |
| 2/D | f2728c4e547e48d98b6b9fb80e5ce8c2 | completed | 555.0957382080087 | 45455 | 30561 | 1.266996 |
| 2/B | 29ee5a96a90a4658a29ebd4422b43154 | completed | 530.7557132079965 | 40106 | 29508 | 1.068162 |
| 2/E | e15403614ce840a7b4ec30e9086fe782 | completed | 819.9608061249892 | 55325 | 41915 | 1.6463430000000001 |
| 3/C | 8dc5e1f230294f8394599dc436d0b6c7 | completed | 757.489113165997 | 57225 | 38756 | 1.551557 |
| 3/D | 5db1b0d415a240fc801243d8e03512d2 | completed | 545.2414114999992 | 42681 | 28491 | 1.1496570000000002 |
| 3/E | 23669518f1264199bdb214c97909d17e | completed | 415.4304142080073 | 35720 | 23741 | 0.9645839999999999 |
| 3/A | e706f41ce19e421888938b544ca229fe | completed | 523.7099850829982 | 43179 | 29125 | 1.1880089999999999 |
| 3/B | 7bbd5437afde4127a6c3dd6ad9af71b2 | completed | 398.9714910000039 | 33703 | 21801 | 0.9011059999999999 |

- Public 6, hidden 8, enhanced 18 per run; Overall excludes public (26).
- Missing/infrastructure-failed runs are not silently scored as zero.
- All 15 agents end before official scoring; no scores return to any model.
- Development: network none, only own code mount; scoring uses unchanged official policy.
- No Oracle/Critic, retry, fallback, or channel rotation. Unknown usage/cost stays unknown.

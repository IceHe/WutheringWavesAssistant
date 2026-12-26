# OKWW combat backend

The original combat port comes from [ok-oldking/ok-wuthering-waves](https://github.com/ok-oldking/ok-wuthering-waves) at commit `fac98810b2ee4c7b803e386094e40291cd20376a`. The AGPL v3 license is in the WWA repository root.

- Character routines and selected rotation changes were updated through [OKWW 5f5d58f3](https://github.com/ok-oldking/ok-wuthering-waves/commit/5f5d58f31bf7d23aaf177919d0eb76dcf4aa87bf). The registry contains 59 implementations and 69 portrait labels, including Anna and Hiyuki's alternate skin. Iuno, Roccia, Chisa, and Suoming use the standalone app's default resonance-chain and role options.
- Lily's routine, registration, and four matching templates come from [OKWW's Lily commit](https://github.com/ok-oldking/ok-wuthering-waves/commit/3586ce5e8ae18ff1d3e695cfeac2edddeb18506c). WWA requires the heavy channel to stay finished across successive frames and suspends the normal combat HUD checks while her Slumberland indicator is visible.
- `rotation.py` adapts the cooldown, concerto, and rotation methods from OKWW's `src/task/BaseCombatTask.py`. The adapter confirms switching against the WWA frame, rejects downed targets, and bounds switch attempts.
- `backend.py`, `runtime.py`, `inputs.py`, and `vision.py` connect the routines to WWA's task lifetime, window, screenshots, and OCR. `post_message.py` follows the battle input sequence of [ok-script 2.0.20](https://pypi.org/project/ok-script/2.0.20/) using WWA's game window and keybindings. Runtime dependencies are supplied by WWA.
- `templates/` contains the matching assets used by the character registry and combat code. Template filenames retain source resolution and location. The HUD replay fixtures under `tests/core/okww_frames/` contain relevant regions from the upstream `tests/images/` recordings at the same revision.
- The optional daily tacet reward navigation in `src/service/tacet_rewards.py` adapts `find_treasure_icon` and `do_walk_to_box` from OKWW's `src/task/BaseWWTask.py`, using the original `assets/templates/treasure_icon_3840x2160_2925_970.png`. The reward test fixture is a crop of OKWW's `tests/images/treasure2.png`.
- Daily login can also recognize the Lunite Subscription dialog with OKWW's `assets/templates/monthly_card_1920x1080_841_582.png`, used by `find_monthly_card` in `src/task/BaseWWTask.py`.

Run the focused replay and lifecycle checks from the WWA project root:

```powershell
.\py312\python.exe -B -m unittest -v tests.core.okww_combat_test
```

Update the branch with `git fetch origin` followed by `git rebase origin/main`. The release updater may switch branches or reset the checkout.

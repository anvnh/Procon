# HEXUDON technical-check checklist

Use the team account and match assigned by the organizers. The checklist tab calls for LAN, account, clock and trial-play checks. It leaves the IP ranges and server address to be supplied on site. Confirm the session date and seat with the organizers. The Schedule tab currently displays `10/12/2027` even though the repository materials identify the event as PROCON 2026. [Organizer checklist](https://docs.google.com/spreadsheets/d/1dBbp9bCWN5Jb6Bozx9a8xEeX4a39cBn77PfKXwgJn5o/edit?gid=391693311) · [Organizer schedule](https://docs.google.com/spreadsheets/d/1dBbp9bCWN5Jb6Bozx9a8xEeX4a39cBn77PfKXwgJn5o/edit?gid=43450219)

## Local setup and authorized reads

1. **Prepare both builds.** Run `sh run.sh --test` before the session. Verify the Stage 3.5 and Stage 3.6 bundles with `git bundle verify`. Keep the matching source and executable for each build available locally so a checkout, download, or rebuild during a submission window is unnecessary.
2. **Connect to the organizer LAN.** Attach the network cable and use only the assigned address, subnet and server origin. Verify the host resolves and the authorized team API responds from the competition workstation. Check for a proxy, captive portal or TLS failure if the response is unexpected.
3. **Authenticate and choose the match.** Log in with the team account supplied by the organizers and obtain its API token from the website. Put the token, server origin, game ID and optional team ID in the ignored `.env` or a private env file. For an organizer-assigned Active game use `HEXUDON_MODE=active` and the bare game ID. Ordinary Practice uses the team namespace `game_id:team_id`. Shell settings take precedence over the env file. [Technical workflow](../Techinical_Presentation.pptx)
4. **Synchronize time.** Check system time and timezone against the organizer's clock. Use the approved time source. Record several normal API round trips and compare HTTP `Date`, `/state` countdowns and `/day.endsAt`. HTTP `Date` is only a whole-second observation and can be set by a proxy. An absolute epoch is UTC-based regardless of the workstation's display timezone.
5. **Run the field and latency diagnostic.** With permission to read the assigned match, run it once before selection and again during a playable day. The output includes request timings, configuration values and response field names. Store it locally with the match evidence.

   ```sh
   python3 -m benchmarks.stage36_diagnostic --env-file .env
   ```

6. **Verify runtime configuration.** Compare `players` against the participating teams for the assigned match. Compare the returned dimensions, steps, duration per day, fuel, spot stock, agent count, role window and thresholds against the organizer's settings. Confirm the API returns the real `players` value even when the board is withheld. A hidden board can legitimately prevent validation of terrain and spots until later.
7. **Verify the daily protocol.** During a playable day compare `/state.day` and `/day.day`, beginning at zero. Count `traffics` entries against the board's road count, including the smooth Day 1 entries or a documented empty Day 1 list. Repeat on Day 2 and a later day to verify the daily road state. Verify `others` team and agent field shapes, the number of opponents, and whether opponent fuel appears on `/day` or `/state`. Confirm permissions for `/actions` history and the current-day `submit_count` fallback with the organizers.
8. **Run one dry planning cycle.** It produces and validates a local role or action payload for the current phase.

   ```sh
   sh run.sh run-api --env-file .env --once
   ```

## Trial play with organizer authorization

1. **Obtain approval for writes on the assigned match.** Confirm whether trial play is ordinary Practice or Active before using `--submit`. If the organizers assign shared competitive practice with `no_reset`, request an ordinary Practice or authorized Active match for the runner test. The shared competitive service has separate endpoints. [Technical workflow](../Techinical_Presentation.pptx)
2. **Submit roles in the open selection window.** Verify the submitted vector contains one role per configured agent. A manual override uses server agent order. With a hidden board and automatic selection, the final agent is the tanker. Confirm an affirmative acknowledgement and `types_selected` through the website or the authorized team API.

   ```sh
   sh run.sh run-api --env-file .env --once --submit --confirm-active
   ```

3. **Submit a playable day and let it resolve.** Reuse the approved command during an open day. Verify the reported day, exact row durations and affirmative action acknowledgement. Compare the next day's actual carrier locations, patrol fuel, collected brands and standings with the locally validated report. Include a day with a road departure, a wait during refueling, and multiple visits to a shared-brand spot if the assigned test board permits it.
4. **Measure end-to-end time.** Record the observed window, GET round trips and polling delay from opening to first state. Use `roles.timing.json` and `day-*.report.json` for native budget, native wall time, validation and serialization, fresh state and history checks, POST round trip, remaining time before POST and time to acknowledgement. Record the largest recent dispatch overhead and the resulting margin. Compare these values with the shortest assigned window on the competition LAN.
5. **Verify restart behavior between phases.** Stop and restart the same local runner with the same identity and runtime directory after acknowledging a role or action POST. Confirm it skips the confirmed write, picks up the current day, and fetches new actual roads. Use one operator and one local checkpoint writer for each match. Changing the game ID chooses another checkpoint directory.
6. **Resolve uncertain POSTs with server evidence.** After a lost reply, keep the pending checkpoint and inspect team state, the website and any organizer-authorized history. A closed day establishes timing, while affirmative acknowledgement or server history establishes acceptance. If confirmation is unavailable, involve the organizer before clearing a pending entry. Use local mocks for intentional timeouts, HTTP errors, and interrupted submissions.
7. **Verify completion.** For the authorized full trial, keep the runner open until `finished`. Record the official ranking tuple and check `result.json`. Retain sanitized timing and field-shape evidence for the competition readiness sign-off.

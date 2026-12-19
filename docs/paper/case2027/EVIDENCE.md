# Evidence map for the delivery alert paper

Every line number below refers to results.txt in this release. Rows labelled scores or period give AUC, AP, AP divided by the late rate, Brier, ECE, mean score minus late rate and calibration slope, in that order. Confidence bounds are not independent tests.

| Paper item | Source and calculation |
|---|---|
| Abstract | Lines 12, 39, 51, 60-76, 157-168, 123-131 and 149-151. Divide 2,937 by 19,132. The added group has 267 delays among 5,874 orders. |
| Table I and data audit | evaluate.py, input joins, grouping, X and final study calls. Line 7 gives maximum duration and proxy agreement. File hashes appear on lines 2-6. |
| Table II | Lines 8 and 230. Tuples contain total, positives and rate. Subtract train, calibration and test sizes from eligible size for exclusions. |
| Table III and Fig. 1 | Lines 83-85 and 281-283. The last loop of study in evaluate.py constructs ten probability bins and threshold losses for each score. Check the raw tree series alongside both adjusted series. |
| Ranking and review yield | Lines 9-37, 43, 231-259 and 265. Divide hits by slots for precision, by test positives for recall, and precision by test rate for lift. Fitted slopes are on lines 10 and 232. |
| Table IV | Lines 14-40. Silence costs r times 675. Paired rows give adjusted minus raw per order. |
| DataCo flags | Lines 271-274, 284-289 and 314-338. Compare the service groups and equal-cost counts. |
| Table V and monthly composition | Lines 77-96 and 275-283. Multiply gaps by 100. Monthly groups use purchase date after eligibility filtering. |
| Fig. 2 and 28 refits | origins.csv, sensitivity.py extra and correlations, lines 173-187. Shift is test minus calibration log odds. Known is calibration minus training log odds. Delta is adjusted minus raw loss per order. The band includes both endpoints. Seven consecutive origins per block is primary. |
| Table VI and month | Lines 97-99, 142-144 and 149-151. Compare with silence on the same retained orders. |
| Table VII | Lines 114-131. Ratio, policy, alerts, total, per-order change versus raw and paired interval. The 5% queue costs 869 + 594r. Lines 100-113 give rolling counts and estimates. |
| Prior estimation | em_check.csv contains observed and estimated rates for each source and week. Compare em and optimum. See sensitivity.py audit_policies. |
| Table VIII | Lines 152-156 give simulation means. Lines 132-141 give lower and upper bootstrap bounds with columns raw, fixed, oracle, fixed minus raw. |
| Table IX | Lines 49-52. Columns are ratio, original alerts and hits, added alerts and hits, removed alerts and hits. |
| Fig. 3 | Lines 53-59 give block sizes, observed rates and referral rates. The plot uses the full score vectors from study. |
| Weekly monitoring | Lines 60-76 and monitor.csv. Check the date, number at risk, expired promises, observed delays, ordinary and multiplicity-adjusted bounds. The worst_pending column assumes every outstanding order is late. |
| Secondary analyses | Lines 42-48 and 264-270 for geography and review capacity, lines 188-199 and 290-301 for the previous six-origin sensitivity analysis. |
| Refit monitoring | Lines 157-172 and refit_monitor.csv. Each origin admits orders for 14 days. Count a signal once if any weekly check through week 5 or 8 crosses the boundary. Compare with the sign of delta_total. Negative means adjustment helped. Line 60 separately counts the 1,098 alerts issued by week five and their eventual outcomes, pending promises and weekly slots. |

## Clean reproduction protocol

An author who did not run the original evaluation should create a fresh Python 3.14.6 virtual environment outside the original working directory. Install the pinned packages from requirements.txt. Extract the original CSVs under a separate data folder, using one copy per filename. Verify the five input hashes before comparing outputs. Run from a fresh copy of the code archive so the reference figures and logs stay untouched.

    python -u evaluate.py /path/to/raw > rerun.txt
    python verify_outputs.py rerun.txt

Inspect all three generated PDFs against the reference plots. PDF metadata and floating-point rounding can differ across environments. Compare the substantive outputs using this map. Record the reviewer, date, environment, discrepancies, corrections and approval in a separate review record. This protocol does not certify that an independent author has performed the review.

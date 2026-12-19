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

## Promise-length and removed-alert sensitivity checks

Table X uses monitor_intervals.csv. A sign of 1 means recalibration increased final loss, and -1 means it reduced loss. A band of 0.005 excludes absolute changes no larger than 0.005 units per order. This selection differs from requiring at least one added alert. Counts are cumulative through the reported week. The 95% Clopper-Pearson intervals treat refits as independent for description only. Overlapping histories and the exploratory design limit inference.

The 224 rows of monitor_extensions.csv represent eight common looks for each of 28 periods. The original monitor checks additions using 0.05/14. The symmetric variant allocates 0.05/28 to each tail per look, keeping the original 14-look budget. It warns when the upper bound for additions is below 1/11 or the lower bound for removals exceeds 1/11. Neither tail establishes the net loss when both groups change.

The weighted variant monitors additions only. It requires at least 100 matured additions across all groups. It weights one-sided binomial upper bounds for promises of at most 14, 15 to 28 and over 28 calendar days by the proportions of all added orders seen by each check. Each bound uses 0.05/42. An unobserved outcome stratum receives upper bound 1. A missing weighted point estimate means a nonempty stratum had no matured orders or no alerts were added. Weights never use future enrollment. These conservative choices were made after observing the February error. The original signals all had at least 100 matured orders, so the size rule alone would not have changed the result. The follow-up below varies the bound separately.

Run evaluate.py on the inputs listed above, then verify_outputs.py against the new log. The extension writes two CSV files without changing the original log layout.

## Monitor ablations and small changes

Run python ablations.py ../../../data/raw from this directory with the same environment. It runs the original evaluation in ablation_run and writes ablation_checks.csv here. Each of 28 refits has eight weekly checks for four rules. All require 100 mature additions. Group by rule, divisor and start, take any warning up to the week of interest, then join origins.csv by start for the sign of delta.

At week five, pooled bounds with either divisor flag 7 harmful and 1 beneficial refit. Both stratified rules flag 3 harmful and 0 beneficial refits. At week eight the corresponding counts are 9 and 1 for both pooled rules, 5 and 0 for stratified 14, and 4 and 0 for stratified 42. The exploratory divisor 14 across three strata does not adjust for multiple strata. Stratification includes separate confidence bounds as well as weights.

For refit_monitor.csv rows at week 1 with zero added and positive delta_total, the loss increases are 7, 3 and 4. Divide by test_n in origins.csv (1940, 1941 and 2521). All fall within the 0.005 band. Table VIII uses columns 1 through 4 of each projected interval in results.txt in raw, fixed, oracle and fixed minus raw order.

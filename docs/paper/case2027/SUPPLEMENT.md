# Supplementary analysis

## Regional comparator and capacity

The schedule lookup assigns a duration with n examples and l late orders the score (l + 20 times training late rate)/(n + 20). The regional lookup replaces the prior with that schedule score and restricts counts to matching duration and region. Region is the ordered pair of seller and customer states for Olist and the order region plus shipping mode for DataCo. Both lookups receive the same recalibration protocol as the trees.

Olist regional AUC was 0.629. The paired tree advantage was 0.143 [0.117, 0.161]. DataCo regional AUC was 0.730 and the difference was -0.0055 [-0.0094, -0.0015]. Queue evaluation uses the floor of weekly volume times the budget fraction. Tied scores receive fractional credit. Each paired resample pools extra tree hits over the regional lookup and divides by total slots before scaling to 100 reviews.

| History | Percent reviewed | Slots | Schedule hits | Regional hits | Tree hits | 95% interval for extra tree hits per 100 reviews versus regional |
|---|---:|---:|---:|---:|---:|---:|
| Olist |1|183|13.0|11.4|14.0|[-4.40,6.47]|
| Olist |2|373|26.8|26.4|25.7|[-4.60,3.82]|
| Olist |5|950|70.9|58.0|81.0|[-0.50,5.48]|
| Olist |10|1907|100.6|96.0|172.3|[1.01,7.25]|
| Olist |20|3820|154.5|153.0|332.9|[2.20,7.49]|
| DataCo |1|112|106.4|107.5|106.3|[-6.19,3.61]|
| DataCo |2|248|235.6|238.1|238.5|[-3.65,3.96]|
| DataCo |5|645|612.6|614.5|618.1|[-0.86,1.88]|
| DataCo |10|1306|1240.6|1238.1|1242.7|[-0.43,1.12]|
| DataCo |20|2627|2378.8|2366.9|2379.1|[-0.19,1.17]|

At 5% the Olist tree queue finds about 23 more delays than the regional queue in 950 reviews. The interval includes zero. Repeated comparisons share the same orders.

## Prior estimation and interpretation

For each batch let s be the score, c the source late rate, p the unknown batch rate, a=s/c and b=(1-s)/(1-c). The average log likelihood up to a constant is mean(log(p*a+(1-p)*b)). Its derivative decreases in p. If its derivative at zero is nonpositive, zero maximizes the objective. This is why a boundary solution is possible. The independent numerical check compares bounded scalar minimization of negative log likelihood with both endpoints. The adjusted implementation also checks decisions against a separate logit implementation at r=10. Across 28 source-week fits the largest absolute prior discrepancy was below 0.0000003. Agreement checks the arithmetic alone. Model assumptions and the absence of outcome-dependent selection remain unverified.

## Dependence and uncertainty

The main correlation analysis uses 10,000 circular moving-block samples, each joining four sampled runs of seven successive origins with wraparound. Seven origins correspond to 98 days, slightly longer than the calibration history. A sensitivity run joins seven runs of four origins. Each draw recomputes rank ties. The latter gives Pearson [-0.765,-0.274] and Spearman [-0.886,-0.288] for observed shift versus loss change. Earlier versus later shift has Pearson [-0.655,0.074] and Spearman [-0.634,0.123] at four origins. The sign of the estimated slope alone is not a validated decision rule. The changes share a calibration rate with opposite signs, which can induce negative correlation.

For imposed rates the 500 simulations estimate conditional mean loss. For intervals, each of the 2,000 original-week draws estimates separate mean losses among late and on-time orders. Weight these means by the imposed rate and its complement. Subtract raw from adjusted within each draw. This avoids treating repeat draws of the original 675 positives as new evidence. The interval conditions on the fitted scoring functions.

Full per-policy differences at both cost ratios, all three projected loss intervals and both correlation block lengths appear in results.txt. No raw order data are included.

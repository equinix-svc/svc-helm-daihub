# Service Level Agreement: Availability and Service Credits (synthetic demo document)

Document ID: SLA-IPVPN-2026 · Version 1.4

> All content is fictional and written for demonstration purposes only.

## 1. Definitions

**1.1 Month.** A calendar month. For calculation purposes, the total number of minutes in the month is used (a 30-day month has 43,200 minutes).

**1.2 Unavailability.** A period during which the Service cannot carry traffic between the Customer's service endpoints, measured in whole minutes from the moment the outage is detected by the Provider's monitoring or reported by the Customer, whichever is earlier.

**1.3 Monthly Fee.** The recurring monthly charge for the affected Service, excluding one-time fees and taxes.

## 2. Availability commitment

**2.1 Target.** The Provider commits to a monthly availability of **99.95%**.

**2.2 Calculation.** Availability (%) = (Total minutes in the Month − Counted Unavailability minutes) / Total minutes in the Month × 100.

## 3. Exclusions

The following periods are NOT counted as Unavailability:

**3.1 Planned maintenance.** Maintenance performed inside a maintenance window announced to the Customer at least 5 working days in advance.

**3.2 Customer-caused events.** Outages caused by the Customer's equipment, configuration or actions.

**3.3 Force majeure.** Events outside the Provider's reasonable control, including natural disasters and third-party civil works damage to cables that could not be avoided by redundant routing.

## 4. Service credits

**4.1 Credit tiers.** If the monthly availability is below the target, the Customer is entitled to a credit expressed as a percentage of the Monthly Fee:

| Monthly availability | Credit |
|---|---|
| 99.90% or more, but below 99.95% | 10% of the Monthly Fee |
| 99.50% or more, but below 99.90% | 25% of the Monthly Fee |
| Below 99.50% | 50% of the Monthly Fee |

**4.2 Cap.** The total credit for a Month cannot exceed 50% of the Monthly Fee.

**4.3 Claim.** Credits must be claimed by the Customer within 30 days after the end of the Month in which the Unavailability occurred. Credits are applied to a future invoice and are not payable in cash.

**4.4 Sole remedy.** Service credits are the Customer's sole remedy for failure to meet the availability commitment, except in case of gross negligence.

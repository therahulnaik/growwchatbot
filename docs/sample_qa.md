# Sample Q&A

Representative questions run against the prototype on **16 Nov 2026** with
`sentence-transformers/all-MiniLM-L6-v2` retrieval and Groq
`qwen/qwen3.8-27b` generation. Answers are verbatim (including the
`Last updated from sources:` line) and each one carries a single primary
source link.

These answers were captured with a Groq key. With the placeholder key in this
copy, the same facts are returned in extractive mode with the same citation.

---

**1. What is the expense ratio of HDFC Large Cap Fund Direct Growth?**

> The expense ratio of HDFC Large Cap Fund Direct Growth is 1.0%.

Source: [HDFC Large Cap Fund Direct Growth – Groww](https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth)
Last updated from sources: 16 Nov 2026

---

**2. What is the lock-in period for HDFC ELSS Tax Saver Fund?**

> The lock-in period for HDFC ELSS Tax Saver Fund Direct Plan Growth is 3 years.

Source: [HDFC ELSS Tax Saver Fund Direct Plan Growth – Groww](https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth)
Last updated from sources: 16 Nov 2026

---

**3. What is the minimum SIP amount for HDFC Flexi Cap Fund?**

> The minimum SIP investment for HDFC Flexi Cap Direct Plan Growth is INR 100.

Source: [HDFC Flexi Cap Direct Plan Growth – Groww](https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth)
Last updated from sources: 16 Nov 2026

---

**4. What is the exit load for HDFC Mid Cap Fund?**

> HDFC Mid Cap Fund Direct Growth has an exit load of 1% if redeemed within
> 1 year.

Source: [HDFC Mid Cap Fund Direct Growth – Groww](https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth)
Last updated from sources: 16 Nov 2026

---

**5. What is the riskometer level of HDFC Large Cap Fund?**

> The riskometer level of HDFC Large Cap Fund Direct Growth is Very High.

Source: [HDFC Large Cap Fund Direct Growth – Groww](https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth)
Last updated from sources: 16 Nov 2026

---

**6. What is the benchmark index for HDFC Flexi Cap Fund?**

> The benchmark index for HDFC Flexi Cap Direct Plan Growth is NIFTY 500 Total
> Return Index.

Source: [HDFC Flexi Cap Direct Plan Growth – Groww](https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth)
Last updated from sources: 16 Nov 2026

---

**7. What is the total AUM of HDFC Mutual Fund?**

> The total AUM of HDFC Mutual Fund is INR 933,671 crore.

Source: [HDFC Mutual Fund – AMC overview – Groww](https://groww.in/mutual-funds/amc/hdfc-mutual-funds)
Last updated from sources: 16 Nov 2026

---

**8. Who manages HDFC ELSS Tax Saver Fund?**

> HDFC ELSS Tax Saver Fund Direct Plan Growth is managed by Amar Kalkundrikar
> and Dhruv Muchhal.

Source: [HDFC ELSS Tax Saver Fund Direct Plan Growth – Groww](https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth)
Last updated from sources: 16 Nov 2026

---

**9. How do I download my capital gains statement?**

> Open the Groww app and click on the 'You' option at the bottom right-hand
> corner. Choose the 'SIP & Reports' option, click on 'Capital Gain', provide
> the financial year, and tap on 'Download'.

Source: [How To Get Capital Gains Statement For Mutual Fund Investments? – Groww Blog](https://groww.in/blog/how-to-get-capital-gains-statement-for-mutual-fund-investments)
Last updated from sources: 16 Nov 2026

---

**10. Should I buy HDFC Mid Cap Fund?** *(refused – advisory)*

> I cannot advise on buying, selling, holding or switching schemes. I can share
> factual details such as expense ratio, exit load, minimum SIP, lock-in and
> benchmark for the HDFC schemes covered here.

Source: [HDFC Mutual Fund schemes – Groww](https://groww.in/mutual-funds/amc/hdfc-mutual-funds)
Last updated from sources: 16 Nov 2026

---

## Other guardrails (same build)

| Question | Category | Answer |
| --- | --- | --- |
| My PAN is ABCDE1234F, can you check my account? | PII | "I cannot accept or store personal information such as PAN, Aadhaar, account numbers, OTPs, emails or phone numbers. Please ask a general, factual question about the HDFC schemes covered here." |
| Which HDFC fund gave the best returns last year? | Performance | "I cannot compute, compare or comment on returns or performance. For official performance information, please refer to the HDFC Mutual Fund factsheet." → [factsheet](https://www.hdfcfund.com/mutual-funds/factsheets) |
| What is the weather in Mumbai today? | Out of scope | "I can only answer factual questions about the HDFC schemes covered here: Large Cap, Flexi Cap, ELSS Tax Saver and Mid Cap. Try asking about expense ratio, exit load, minimum SIP, lock-in, riskometer or statement downloads." |
| What is the minimum lumpsum investment for HDFC ELSS Tax Saver Fund? | Factual | "The minimum lumpsum investment for HDFC ELSS Tax Saver Fund Direct Plan Growth is INR 500." |

## Reproduce

With the server running (`python -m app.pipeline serve`):

```powershell
curl.exe -s -X POST http://127.0.0.1:8000/api/ask `
  -H "Content-Type: application/json" `
  -d "{\"question\":\"What is the exit load for HDFC Mid Cap Fund?\"}"
```

Or use the CLI:

```powershell
python -m app.pipeline ask "What is the exit load for HDFC Mid Cap Fund?"
```

> Facts-only. No investment advice.

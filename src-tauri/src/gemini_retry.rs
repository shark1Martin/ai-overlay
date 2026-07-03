//! Retries for transient Gemini API failures (429, 503 overload, etc.).

use std::time::Duration;

use reqwest::{Client, StatusCode};

const MAX_ATTEMPTS: u32 = 5;

fn status_is_retryable(status: StatusCode) -> bool {
    matches!(
        status.as_u16(),
        408 | 429 | 500 | 502 | 503 | 504
    )
}

fn parse_retry_after_ms(headers: &reqwest::header::HeaderMap) -> Option<u64> {
    let raw = headers.get("retry-after")?.to_str().ok()?;
    if let Ok(secs) = raw.parse::<u64>() {
        return Some((secs.saturating_mul(1000)).min(120_000).max(100));
    }
    None
}

async fn sleep_before_retry(attempt: u32, retry_after_ms: Option<u64>) {
    let exp_ms = (400u64 * 2u64.pow(attempt.min(5))).min(12_000);
    let ms = match retry_after_ms {
        Some(h) if h > 0 => h.min(120_000).max(100),
        _ => exp_ms,
    };
    tokio::time::sleep(Duration::from_millis(ms)).await;
}

/// POST JSON; on success returns response body. Retries on overload / rate limit.
pub async fn post_json_body(
    client: &Client,
    url: &str,
    api_key: &str,
    body: &serde_json::Value,
) -> Result<String, String> {
    let mut last_err = String::new();

    for attempt in 0..MAX_ATTEMPTS {
        let resp = client
            .post(url)
            .header("x-goog-api-key", api_key)
            .header("Content-Type", "application/json")
            .json(body)
            .send()
            .await
            .map_err(|e| format!("Gemini request failed: {}", e))?;

        let status = resp.status();
        let retry_after_ms = parse_retry_after_ms(resp.headers());
        let text = resp
            .text()
            .await
            .map_err(|e| format!("Read failed: {}", e))?;

        if status.is_success() {
            return Ok(text);
        }

        let snippet = text.chars().take(400).collect::<String>();
        last_err = format!("Gemini error ({}): {}", status, snippet);

        if !status_is_retryable(status) || attempt + 1 == MAX_ATTEMPTS {
            return Err(last_err);
        }

        sleep_before_retry(attempt, retry_after_ms).await;
    }

    Err(last_err)
}

/// POST JSON; on success returns the response for streaming. Retries on transient errors before any body bytes are read.
pub async fn post_json_for_stream(
    client: &Client,
    url: &str,
    api_key: &str,
    body: &serde_json::Value,
) -> Result<reqwest::Response, String> {
    let mut last_err = String::new();

    for attempt in 0..MAX_ATTEMPTS {
        let resp = client
            .post(url)
            .header("x-goog-api-key", api_key)
            .header("Content-Type", "application/json")
            .json(body)
            .send()
            .await
            .map_err(|e| format!("Gemini request failed: {}", e))?;

        let status = resp.status();
        if status.is_success() {
            return Ok(resp);
        }

        let retry_after_ms = parse_retry_after_ms(resp.headers());
        let text = resp
            .text()
            .await
            .unwrap_or_default();
        let snippet = text.chars().take(400).collect::<String>();
        last_err = format!("Gemini error ({}): {}", status, snippet);

        if !status_is_retryable(status) || attempt + 1 == MAX_ATTEMPTS {
            return Err(last_err);
        }

        sleep_before_retry(attempt, retry_after_ms).await;
    }

    Err(last_err)
}

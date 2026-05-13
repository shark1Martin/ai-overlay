use std::error::Error;
use std::time::Duration;

use futures::StreamExt;
use serde::Deserialize;
use tauri::{AppHandle, Emitter};

const GEMINI_GENERATE_URL: &str =
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent";
const GEMINI_STREAM_URL: &str =
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:streamGenerateContent?alt=sse";

fn http_client() -> reqwest::Client {
    reqwest::Client::builder()
        // Large multimodal bodies can be slow to upload on some networks.
        .timeout(Duration::from_secs(120))
        .connect_timeout(Duration::from_secs(25))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new())
}

/// reqwest's top-level message is often vague; chain `source()` for TLS/DNS/timeout hints.
fn format_reqwest_error(e: reqwest::Error) -> String {
    let mut s = e.to_string();
    let mut cur = e.source();
    for _ in 0..6 {
        let Some(err) = cur else { break };
        s.push_str(" → ");
        s.push_str(&err.to_string());
        cur = err.source();
    }
    s
}

#[derive(Debug, Deserialize)]
struct ChatCompletionChunk {
    choices: Vec<ChunkChoice>,
}

#[derive(Debug, Deserialize)]
struct ChunkChoice {
    delta: Delta,
}

#[derive(Debug, Deserialize)]
struct Delta {
    content: Option<String>,
}

#[derive(Debug, Deserialize)]
struct GeminiResponse {
    candidates: Option<Vec<GeminiCandidate>>,
}

#[derive(Debug, Deserialize)]
struct GeminiCandidate {
    content: Option<GeminiContent>,
}

#[derive(Debug, Deserialize)]
struct GeminiContent {
    parts: Option<Vec<GeminiPart>>,
}

#[derive(Debug, Deserialize)]
struct GeminiPart {
    text: Option<String>,
}

#[tauri::command]
pub async fn ask_ai(
    api_key: String,
    context: String,
    prompt: String,
    provider: String,
    screenshot_mime: Option<String>,
    screenshot_base64: Option<String>,
) -> Result<String, String> {
    match provider.as_str() {
        "gemini" => ask_gemini(&api_key, &context, &prompt, &screenshot_mime, &screenshot_base64).await,
        _ => ask_openai(&api_key, &context, &prompt, &screenshot_mime, &screenshot_base64).await,
    }
}

fn openai_user_content(
    prompt: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> serde_json::Value {
    if let (Some(mime), Some(b64)) = (screenshot_mime, screenshot_base64) {
        if !mime.is_empty() && !b64.is_empty() {
            return serde_json::json!([
                { "type": "text", "text": prompt },
                {
                    "type": "image_url",
                    "image_url": { "url": format!("data:{};base64,{}", mime, b64) }
                }
            ]);
        }
    }
    serde_json::Value::String(prompt.to_string())
}

fn gemini_content_parts(
    context: &str,
    prompt: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Vec<serde_json::Value> {
    let mut parts = vec![serde_json::json!({
        "text": format!(
            "You are an AI overlay assistant. You provide concise, helpful answers.\n\n\
             Context from the user's screen (text):\n---\n{}\n---",
            context
        )
    })];

    if let (Some(mime), Some(b64)) = (screenshot_mime, screenshot_base64) {
        if !mime.is_empty() && !b64.is_empty() {
            parts.push(serde_json::json!({
                "inline_data": { "mime_type": mime, "data": b64 }
            }));
        }
    }

    parts.push(serde_json::json!({
        "text": format!("\nUser question:\n{}", prompt)
    }));

    parts
}

async fn ask_openai(
    api_key: &str,
    context: &str,
    prompt: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Result<String, String> {
    let client = http_client();

    let system_prompt = format!(
        "You are an AI overlay assistant. You provide concise, helpful answers. \
         The user message may include a screenshot of their monitor; use it together with any text context. \
         Additional text context from accessibility / OCR:\n---\n{}\n---",
        context
    );

    let user_content = openai_user_content(prompt, screenshot_mime, screenshot_base64);

    let body = serde_json::json!({
        "model": "gpt-4o",
        "messages": [
            { "role": "system", "content": system_prompt },
            { "role": "user", "content": user_content }
        ],
        "max_tokens": 2048
    });

    let resp = client
        .post("https://api.openai.com/v1/chat/completions")
        .header("Authorization", format!("Bearer {}", api_key))
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("OpenAI request failed: {}", format_reqwest_error(e)))?;

    let status = resp.status();
    let text = resp.text().await.map_err(|e| format!("Read failed: {}", e))?;

    if !status.is_success() {
        return Err(format!("OpenAI error ({}): {}", status, truncate(&text, 200)));
    }

    let json: serde_json::Value =
        serde_json::from_str(&text).map_err(|e| format!("Parse failed: {}", e))?;

    json["choices"][0]["message"]["content"]
        .as_str()
        .map(|s| s.to_string())
        .ok_or_else(|| "No response content".to_string())
}

async fn ask_gemini(
    api_key: &str,
    context: &str,
    prompt: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Result<String, String> {
    let client = http_client();

    let parts = gemini_content_parts(context, prompt, screenshot_mime, screenshot_base64);

    let body = serde_json::json!({
        "contents": [{ "parts": parts }]
    });

    let resp = client
        .post(GEMINI_GENERATE_URL)
        .header("x-goog-api-key", api_key)
        .header("Content-Type", "application/json")
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("Gemini request failed: {}", format_reqwest_error(e)))?;

    let status = resp.status();
    let text = resp.text().await.map_err(|e| format!("Read failed: {}", e))?;

    if !status.is_success() {
        return Err(format!("Gemini error ({}): {}", status, truncate(&text, 200)));
    }

    let json: GeminiResponse =
        serde_json::from_str(&text).map_err(|e| format!("Parse failed: {}", e))?;

    let reply = json
        .candidates
        .and_then(|c| c.into_iter().next())
        .and_then(|c| c.content)
        .and_then(|c| c.parts)
        .map(|parts| parts.into_iter().filter_map(|p| p.text).collect::<Vec<_>>().join(""))
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("No response from Gemini. Raw: {}", truncate(&text, 300)))?;

    Ok(reply)
}

#[tauri::command]
pub async fn ask_ai_stream(
    app: AppHandle,
    api_key: String,
    context: String,
    prompt: String,
    provider: String,
    request_id: String,
    screenshot_mime: Option<String>,
    screenshot_base64: Option<String>,
) -> Result<(), String> {
    let result = match provider.as_str() {
        "gemini" => stream_gemini(
            &app,
            &api_key,
            &context,
            &prompt,
            &request_id,
            &screenshot_mime,
            &screenshot_base64,
        )
        .await,
        _ => stream_openai(
            &app,
            &api_key,
            &context,
            &prompt,
            &request_id,
            &screenshot_mime,
            &screenshot_base64,
        )
        .await,
    };

    // Always emit done to unblock the frontend
    let _ = app.emit(
        &format!("ai-stream-{}", request_id),
        serde_json::json!({ "done": true }),
    );

    result
}

async fn stream_openai(
    app: &AppHandle,
    api_key: &str,
    context: &str,
    prompt: &str,
    request_id: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Result<(), String> {
    let client = http_client();

    let system_prompt = format!(
        "You are an AI overlay assistant. You provide concise, helpful answers. \
         The user message may include a screenshot of their monitor; use it together with any text context. \
         Additional text context from accessibility / OCR:\n---\n{}\n---",
        context
    );

    let user_content = openai_user_content(prompt, screenshot_mime, screenshot_base64);

    let body = serde_json::json!({
        "model": "gpt-4o",
        "stream": true,
        "messages": [
            { "role": "system", "content": system_prompt },
            { "role": "user", "content": user_content }
        ],
        "max_tokens": 2048
    });

    let resp = client
        .post("https://api.openai.com/v1/chat/completions")
        .header("Authorization", format!("Bearer {}", api_key))
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("OpenAI request failed: {}", format_reqwest_error(e)))?;

    let status = resp.status();
    if !status.is_success() {
        let err_text = resp.text().await.unwrap_or_default();
        return Err(format!("OpenAI error ({}): {}", status, truncate(&err_text, 200)));
    }

    let mut stream = resp.bytes_stream();
    let mut buffer = String::new();

    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|e| format!("Stream error: {}", e))?;
        buffer.push_str(&String::from_utf8_lossy(&chunk));

        while let Some(line_end) = buffer.find('\n') {
            let line = buffer[..line_end].trim().to_string();
            buffer = buffer[line_end + 1..].to_string();

            if line.is_empty() || line == "data: [DONE]" {
                continue;
            }

            if let Some(data) = line.strip_prefix("data: ") {
                if let Ok(chunk) = serde_json::from_str::<ChatCompletionChunk>(data) {
                    if let Some(choice) = chunk.choices.first() {
                        if let Some(content) = &choice.delta.content {
                            let _ = app.emit(
                                &format!("ai-stream-{}", request_id),
                                serde_json::json!({ "token": content }),
                            );
                        }
                    }
                }
            }
        }
    }

    Ok(())
}

async fn stream_gemini(
    app: &AppHandle,
    api_key: &str,
    context: &str,
    prompt: &str,
    request_id: &str,
    screenshot_mime: &Option<String>,
    screenshot_base64: &Option<String>,
) -> Result<(), String> {
    let client = http_client();

    let parts = gemini_content_parts(context, prompt, screenshot_mime, screenshot_base64);

    let body = serde_json::json!({
        "contents": [{ "parts": parts }]
    });

    let resp = client
        .post(GEMINI_STREAM_URL)
        .header("x-goog-api-key", api_key)
        .header("Content-Type", "application/json")
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("Gemini request failed: {}", format_reqwest_error(e)))?;

    let status = resp.status();
    if !status.is_success() {
        let err_text = resp.text().await.unwrap_or_default();
        return Err(format!("Gemini error ({}): {}", status, truncate(&err_text, 200)));
    }

    let mut stream = resp.bytes_stream();
    let mut buffer = String::new();

    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|e| format!("Stream error: {}", e))?;
        buffer.push_str(&String::from_utf8_lossy(&chunk));

        while let Some(line_end) = buffer.find('\n') {
            let line = buffer[..line_end].trim().to_string();
            buffer = buffer[line_end + 1..].to_string();

            if line.is_empty() {
                continue;
            }

            if let Some(data) = line.strip_prefix("data: ") {
                if let Ok(resp) = serde_json::from_str::<GeminiResponse>(data) {
                    if let Some(cands) = resp.candidates {
                        for cand in cands {
                            if let Some(content) = cand.content {
                                if let Some(parts) = content.parts {
                                    for p in parts {
                                        if let Some(t) = p.text {
                                            if !t.is_empty() {
                                                let _ = app.emit(
                                                    &format!("ai-stream-{}", request_id),
                                                    serde_json::json!({ "token": t }),
                                                );
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    Ok(())
}

fn truncate(s: &str, max: usize) -> &str {
    if s.len() <= max {
        s
    } else {
        &s[..max]
    }
}

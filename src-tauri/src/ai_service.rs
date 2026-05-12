use futures::StreamExt;
use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter};

#[derive(Debug, Serialize, Deserialize)]
#[allow(dead_code)]
struct ChatMessage {
    role: String,
    content: String,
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

#[tauri::command]
pub async fn ask_ai(
    api_key: String,
    context: String,
    prompt: String,
) -> Result<String, String> {
    let client = reqwest::Client::new();

    let system_prompt = format!(
        "You are an AI overlay assistant that helps users with whatever is on their screen. \
         You provide concise, helpful answers. Here is the context from the user's active window:\n\n\
         ---\n{}\n---",
        context
    );

    let body = serde_json::json!({
        "model": "gpt-4o",
        "messages": [
            { "role": "system", "content": system_prompt },
            { "role": "user", "content": prompt }
        ],
        "max_tokens": 2048
    });

    let resp = client
        .post("https://api.openai.com/v1/chat/completions")
        .header("Authorization", format!("Bearer {}", api_key))
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("Request failed: {}", e))?;

    let json: serde_json::Value = resp.json().await.map_err(|e| format!("Parse failed: {}", e))?;

    json["choices"][0]["message"]["content"]
        .as_str()
        .map(|s| s.to_string())
        .ok_or_else(|| "No response content".to_string())
}

#[tauri::command]
pub async fn ask_ai_stream(
    app: AppHandle,
    api_key: String,
    context: String,
    prompt: String,
    request_id: String,
) -> Result<(), String> {
    let client = reqwest::Client::new();

    let system_prompt = format!(
        "You are an AI overlay assistant that helps users with whatever is on their screen. \
         You provide concise, helpful answers. Here is the context from the user's active window:\n\n\
         ---\n{}\n---",
        context
    );

    let body = serde_json::json!({
        "model": "gpt-4o",
        "stream": true,
        "messages": [
            { "role": "system", "content": system_prompt },
            { "role": "user", "content": prompt }
        ],
        "max_tokens": 2048
    });

    let resp = client
        .post("https://api.openai.com/v1/chat/completions")
        .header("Authorization", format!("Bearer {}", api_key))
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("Request failed: {}", e))?;

    let mut stream = resp.bytes_stream();
    let mut buffer = String::new();

    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|e| format!("Stream error: {}", e))?;
        buffer.push_str(&String::from_utf8_lossy(&chunk));

        while let Some(line_end) = buffer.find('\n') {
            let line = buffer[..line_end].trim().to_string();
            buffer = buffer[line_end + 1..].to_string();

            if line.is_empty() || line == "data: [DONE]" {
                if line == "data: [DONE]" {
                    let _ = app.emit(
                        &format!("ai-stream-{}", request_id),
                        serde_json::json!({ "done": true }),
                    );
                }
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

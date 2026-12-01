use super::*;
use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};

#[tokio::test]
async fn sends_one_ordered_pool_and_reads_results_by_original_index() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0")
        .await
        .expect("listener");
    let endpoint = Url::parse(&format!(
        "http://{}/compatible-api/v1/reranks",
        listener.local_addr().expect("address")
    ))
    .expect("test URL");
    let server = tokio::spawn(async move {
        let mut conn = BufReader::new(listener.accept().await.expect("client").0);
        let mut line = String::new();
        conn.read_line(&mut line).await.expect("request line");
        assert_eq!(line, "POST /compatible-api/v1/reranks HTTP/1.1\r\n");
        let mut headers = std::collections::HashMap::new();
        loop {
            line.clear();
            assert_ne!(conn.read_line(&mut line).await.expect("header"), 0);
            if line == "\r\n" {
                break;
            }
            let (name, value) = line.trim_end().split_once(':').expect("valid header");
            headers.insert(name.to_ascii_lowercase(), value.trim().to_owned());
        }
        assert_eq!(headers["authorization"], "Bearer test-token");
        let mut body = vec![0; headers["content-length"].parse().expect("length")];
        conn.read_exact(&mut body).await.expect("body");
        assert_eq!(
            serde_json::from_slice::<Value>(&body).expect("JSON"),
            json!({
                "model":"qwen3.7-text-rerank", "query":"needle", "documents":["hay", "needle"], "top_n":2, "return_documents":false
            })
        );
        let result =
            r#"{"results":[{"index":1,"relevance_score":0.8},{"index":0,"relevance_score":0.1}]}"#;
        conn.get_mut()
            .write_all(
                format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{result}",
                    result.len()
                )
                .as_bytes(),
            )
            .await
            .expect("reply");
    });
    let model = QwenRerank::new(endpoint, "test-token").expect("model");
    let scores = model
        .scores("needle", &["hay".into(), "needle".into()], None)
        .await
        .expect("rerank");
    assert_eq!(
        scores,
        [
            RerankScore {
                index: 1,
                score: 0.8
            },
            RerankScore {
                index: 0,
                score: 0.1
            }
        ]
    );
    server.await.expect("request verified");
}

#[tokio::test]
async fn cancelled_and_oversized_requests_fail_without_sending() {
    let model = QwenRerank::new(
        Url::parse("http://127.0.0.1:1/v1/reranks").expect("URL"),
        "test",
    )
    .expect("model");
    assert!(
        model
            .scores("q", &[], None)
            .await
            .expect("empty pool")
            .is_empty()
    );
    let cancelled = CancellationToken::new();
    cancelled.cancel();
    let error = model
        .scores("q", &["text".into()], Some(&cancelled))
        .await
        .expect_err("cancelled");
    assert_eq!(error.code(), EngineError::CANCELLED);
    let error = model
        .scores("q", &vec!["text".into(); 501], None)
        .await
        .expect_err("oversize");
    assert_eq!(error.code(), EngineError::INVALID_ARGUMENT);
}

#[test]
fn rejects_partial_invalid_or_duplicated_results() {
    for response in [
        r#"{"results":[]}"#,
        r#"{"results":[{"index":0,"relevance_score":0.5},{"index":0,"relevance_score":1}]}"#,
        r#"{"results":[{"index":0,"relevance_score":0.5},{"index":2,"relevance_score":1}]}"#,
        r#"{"results":[{"index":0,"relevance_score":1e60},{"index":1,"relevance_score":1}]}"#,
        r#"{"results":[{"index":0,"relevance_score":"echoed text"}]}"#,
    ] {
        let error = parse_scores(response.as_bytes(), 2).expect_err("invalid response");
        assert!(!error.message().contains("echoed text"));
    }
}

# DVD Keeper

DVDの記録管理を行うサービスを担います

## 概要

このプロジェクトは、DVDの記録管理を実施します

### 主な機能

- **オブジェクト管理**: s3上のDVD情報を管理します
- **メタデータ同期**: S3へのファイルアップロードを契機にDynamoDBへメタデータを自動登録します
- **メタデータ更新**: DynamoDB INSERTをトリガに追加情報を自動取得し反映します
- **Markdown出力**: DynamoDBのデータをMarkdown形式でS3に出力します（AI RAG検索用途）
- **RAG検索**: Bedrock Knowledge BaseによりS3上のMarkdownを週次インデックス化し、RAG検索を提供します
- **ナレッジ検索API**: Bedrock Agentic Retrievalを用いたナレッジベース検索APIをHTTP API経由で提供します
- **UI**: WEBUIから、キーワードおよびFuzzy検索を行います(予定)

### ワークフロー

```
S3 Upload → S3イベント通知 → Lambda(S3→DynamoDB) → DynamoDB
                                      ↓ (失敗時)              ↓ (INSERT)
                               Lambda Destinations   Lambda(DynamoDB Update)
                                 → SNS通知              ↓               ↓ (失敗時)
                                                    DynamoDB更新      S3保存
                                                         ↓ (エラー時)
                                                   CloudWatch Alarm → SNS通知

EventBridge Scheduler(毎週日曜AM3:00 JST) → Lambda(全量Markdown出力) → S3(Markdown)
                                                     ↓ (開始時)         ↓ (失敗時)
                                                  SNS通知         Lambda Destinations → SNS通知

DynamoDB Stream(MODIFY) → Lambda(差分Markdown出力) → S3(Markdown上書き)
                                   ↓ (失敗時)
                             S3(失敗レコード保存) + CloudWatch Alarm → SNS通知

Bedrock Knowledge Base (週次・毎週日曜) → S3(Markdown) をインデックス化 → RAG検索可能

API Gateway(HTTP API) POST /search → Lambda(KnowledgeSearch) → Bedrock agentic_retrieve_stream → Knowledge Base
```

1. S3の指定パス配下にファイルをアップロード
2. S3イベント通知がLambda(S3→DynamoDB)を起動
3. LambdaがファイルメタデータをDynamoDBに保存
4. Lambda実行失敗時、Lambda DestinationsによりSNSへ通知
5. WebSearchを通して追加情報を取得しDynamoDBを更新
6. 取得失敗時はS3に失敗レコードを保存（次回実行用）
7. Lambda(DynamoDB Update)のエラーをCloudWatch Alarmで監視し、1件以上発生でSNS通知
8. EventBridge Scheduler(毎週日曜AM3:00 JST)がLambda(全量Markdown出力)を起動、Lambda開始時にSNSへ起動通知を送信
9. DynamoDBを全件スキャンしてMarkdownをS3に出力（AI RAG検索用）
10. Lambda失敗時、Lambda DestinationsによりSNSへ通知
11. DynamoDB Stream(MODIFYイベント)がLambda(差分Markdown出力)を起動（60秒バッファリング）
12. 更新されたレコードのMarkdownのみS3に上書き出力
13. 失敗時はS3に失敗レコード保存、CloudWatch AlarmでSNS通知

### アーキテクチャ
- ストレージ
  S3
- メタデータ
  DynamoDB
- 通知
  SNS (Lambda実行失敗時 / CloudWatch Alarm)
- コンピュート
  Lambda (Python 3.14 / Go)
- IaC
  AWS SAM
- Web(予定)
  CloudFront + API Gateway + Cognito
- AI
  Bedrock Knowledge Base (MANAGED型、S3データソース、週次同期)
  Bedrock agentic_retrieve_stream (MANAGED型、RetrievalInstruction付き)
  BedrockAgentCore Memory (セッション管理、3日間保持)
- API
  HTTP API (API Gateway) + Lambda (KnowledgeSearch)

### 技術スタック

- Python 3.14
- Go
- AWS SAM CLI
- uv (パッケージ管理)

## セットアップ

### パラメータストア

| パラメータパス | 説明 |
|---|---|
| `/dvd-keeper/dynamo/dbname` | DynamoDB テーブル名 |
| `/dvd-keeper/s3/object-home-path` | データ格納先path(s3://...) |
| `/dvd-keeper/sns/failure-topic` | Lambda失敗通知用SNSトピックARN |
| `/dvd-keeper/s3/event-failed-store` | DynamoDB更新失敗レコード保存先パス(s3://...) |
| `/dvd-keeper/dynamo/stream-arn` | DynamoDB Stream ARN |
| `/dvd-keeper/s3/markdown-output-path` | Markdown出力先パス(s3://...) |
| `/dvd-keeper/s3/markdown-failed-store` | Markdown差分更新失敗レコード保存先パス(s3://...) |

### SAM デプロイ設定

`samconfig.example.toml` をコピーして `samconfig.toml` を作成してください。

```bash
cp samconfig.example.toml samconfig.toml
```

必要に応じて `samconfig.toml` の値を環境に合わせて編集してください。

### 依存インストール

```bash
uv sync
```

### デプロイ

```bash
sam build
sam deploy
```

### S3 イベント通知設定

デプロイ後、既存のS3バケットにLambdaへのイベント通知を設定します。

```bash
aws s3api put-bucket-notification-configuration \
  --bucket <バケット名> \
  --notification-configuration '{
    "LambdaFunctionConfigurations": [
      {
        "LambdaFunctionArn": "<Lambda関数のARN>",
        "Events": ["s3:ObjectCreated:*"],
        "Filter": {
          "Key": {
            "FilterRules": [
              {"Name": "prefix", "Value": "<object-home-path のプレフィックス>"}
            ]
          }
        }
      }
    ]
  }'
```

- `<バケット名>`: SSMパラメータ `/dvd-keeper/s3/object-home-path` のバケット部分
- `<Lambda関数のARN>`: `sam deploy` の出力 `S3ToDynamoFunctionArn` を参照
- `<object-home-path のプレフィックス>`: SSMパラメータのパス部分（バケット名以降）

### DynamoDB Streams 設定

`sam deploy` 前に以下を手動で実施してください。

1. DynamoDB テーブルの Streaming を有効化（StreamViewType: NEW_IMAGE）
2. 取得した Stream ARN を SSMパラメータ `/dvd-keeper/dynamo/stream-arn` に登録

### Knowledge Base 初回同期

`sam deploy` 後、Knowledge Base は自動的に作成されますが、初回のデータ同期は手動で実行する必要があります。以降は毎週日曜日に自動同期します。

## テスト

```bash
uv run pytest
```

### DynamoDB Update Lambda テスト

```bash
cd lambda/dynamo-update
go test -v ./...
```

## DynamoDB Update Lambda (`lambda/dynamo-update/`)

### 概要

DynamoDB InsertをトリガにWebSearchを実施し追加情報を取得。取得した情報でDynamoDBを更新する

### 環境変数

| 変数名 | 説明 | 参照SSMパラメータ |
|---|---|---|
| `DYNAMODB_TABLE_NAME` | DynamoDB テーブル名 | `/dvd-keeper/dynamo/dbname` |
| `FAILURE_S3_PATH` | 失敗レコード保存先パス(s3://...) | `/dvd-keeper/s3/event-failed-store` |

### 検索キーワード変換ロジック

1. filename を大文字化 + `_` → `-` に変換
2. 失敗時: 記号を除去し英数字のみに変換
3. 失敗時: 英字と数字の境界にハイフンを挿入

### ビルド

```bash
cd lambda/dynamo-update
go build ./...
```

## DynamoDB to Markdown Lambda (`src/handlers/dynamo_to_markdown.py`)

### 概要

DynamoDB のデータを Markdown 形式で S3 に出力する。AI RAG 検索用途として利用する。

### 環境変数

| 変数名 | 説明 | 参照SSMパラメータ |
|---|---|---|
| `DYNAMODB_TABLE_NAME` | DynamoDB テーブル名 | `/dvd-keeper/dynamo/dbname` |
| `MARKDOWN_OUTPUT_PATH` | Markdown出力先パス(s3://...) | `/dvd-keeper/s3/markdown-output-path` |
| `SNS_TOPIC_ARN` | 通知用SNSトピックARN | `/dvd-keeper/sns/failure-topic` |
| `MARKDOWN_FAILED_STORE_PATH` | 差分更新失敗レコード保存先パス(s3://...) | `/dvd-keeper/s3/markdown-failed-store` |

### ハンドラ

| ハンドラ名 | トリガ | 動作 |
|---|---|---|
| `full_sync_handler` | EventBridge（週次スケジュール / 手動） | 出力先S3を全削除後、DynamoDBを全件スキャンしてMarkdownを出力。起動時にSNS通知 |
| `incremental_handler` | DynamoDB Stream（MODIFYイベント） | 更新されたレコードのMarkdownのみS3に上書き出力。失敗時はS3に失敗レコードを保存 |

### Markdownフォーマット

```markdown
# filename: <primary_key>
## 概要
<RAG検索向けの自然文。各プラットフォームコードを含む>
## レコード
- **<ColumnName>** <カラムの説明>: <value>
```

### テスト

```bash
uv run pytest tests/test_dynamo_to_markdown.py
```

## Knowledge Search Lambda (`src/handlers/knowledge_search.py`)

### 概要

Bedrock Agentic Retrievalを用いてKnowledge Baseを検索し、回答を生成するAPIハンドラ。HTTP API経由で `POST /search` エンドポイントとして公開される。

### エンドポイント

```
POST https://<api-id>.execute-api.<region>.amazonaws.com/v1/search
```

### リクエスト

```json
{
  "query": "検索クエリ（必須）",
  "maxAgentIteration": 2,
  "sessionId": "セッションID（省略可）",
  "actorId": "アクターID（sessionId指定時は必須）"
}
```

### レスポンス

```json
{
  "answer": "生成された回答テキスト",
  "sources": ["参照したドキュメント識別子", "..."]
}
```

### 環境変数

| 変数名 | 説明 |
|---|---|
| `KNOWLEDGE_BASE_ID` | Bedrock Knowledge Base ID |
| `RETRIEVAL_INSTRUCTION_ID` | Bedrock Retrieval Instruction ID |
| `MEMORY_ID` | BedrockAgentCore Memory ID |

### テスト

```bash
uv run pytest tests/test_knowledge_search.py
```

## コードスクレイパー (`scraper/avwiki/`)

### 概要

スクレイピングで、各プラットフォーム（FANZA / MGS / SOKMIL）のコンテンツIDを取得する Go モジュールです。

### セットアップ

```bash
cd scraper
go mod download
```

### 使い方

```go
import "github.com/leaf2miya/dvd-keeper/scraper/avwiki"

client := avwiki.NewClient()
result, err := client.Search("NHDTB-096")
```

レスポンス:

```json
{
  "status": "succeeded",
  "error_message": "",
  "manufacturer_code": "NHDTB-096",
  "fanza_code": "1nhdtb00096",
  "mgs_code": "116NHDTB-096",
  "sokmil_code": "item282537"
}
```

### ビルド

```bash
cd scraper
go build ./...
```

### テスト

```bash
cd scraper
go test -v ./...
```

## DMM 商品検索 API クライアント (`dmm-client/`)

### 概要

DMM アフィリエイト API v3 の商品情報 API を利用して商品を検索する Go クライアントです。

### セットアップ

```bash
cd dmm-client
go mod download
```

### 使い方

```go
import dmmclient "github.com/leaf2miya/dvd-keeper/dmm-client"

c, err := dmmclient.NewClient("your-affiliate-id-990", "your-api-id", "DMM.com")
if err != nil {
    log.Fatal(err)
}

resp, err := c.SearchItemList(dmmclient.SearchItemListParams{
    Keyword: "DVD",
    Length:  20,
})
```

### ビルド

```bash
cd dmm-client
go build ./...
```

### テスト

```bash
cd dmm-client
go test ./...
```

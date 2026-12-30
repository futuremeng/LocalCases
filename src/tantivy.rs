use std::collections::HashSet;

use tantivy::{
    IndexReader, ReloadPolicy,
    directory::MmapDirectory,
    query::QueryParser,
    schema::{
        FAST, Field, INDEXED, IndexRecordOption, NumericOptions, STORED, Schema, TextFieldIndexing,
        TextOptions,
    },
    tokenizer::{RAW_TOKENIZER_NAME, RemoveLongFilter, StopWordFilter, TextAnalyzer},
};

use crate::CONFIG;

pub struct Searcher {
    pub reader: IndexReader,
    pub query_parser: QueryParser,
    pub id: Field,
    /// Structured (schema v2) fields. `None` for v1 indexes, which are pure
    /// full-text and cannot answer filtered/aggregated questions.
    pub structured: Option<StructuredFields>,
}

/// Field handles of the structured layer (schema v2).
///
/// `*_s` fields are raw-tokenized text: the whole value is one term, so
/// `court_s:成都市中级人民法院` is an exact term match and the same field can be
/// used for terms aggregations (fast field). 字段与语料系 search::StructuredFields
/// 逐字段全同（2026-12-30 两仓合一对账），统一 re-export，避免双定义撞型。
pub use crate::search::StructuredFields;

pub struct Tan;
impl Tan {
    pub fn schema() -> Schema {
        Self::schema_v2()
    }

    /// The schema: jieba-tokenized full-text fields (same names and boosts as the
    /// first version of this tool) plus raw+fast structured fields for exact
    /// filtering and aggregation.
    pub fn schema_v2() -> Schema {
        let mut schema_builder = Schema::builder();

        let jieba = TextOptions::default().set_indexing_options(
            TextFieldIndexing::default()
                .set_tokenizer("jieba")
                .set_index_option(IndexRecordOption::WithFreqsAndPositions),
        );

        // id is STORED (v1 compat) and FAST (cursor pagination, sorting).
        schema_builder.add_u64_field("id", STORED | FAST);

        for name in [
            "case_id",
            "case_name",
            "court",
            "case_type",
            "procedure",
            "judgment_date",
            "public_date",
            "parties",
            "cause",
            "legal_basis",
            "full_text",
        ] {
            schema_builder.add_text_field(name, jieba.clone());
        }

        // v1-compatible numeric date parts, now also fast fields.
        let num = NumericOptions::default().set_indexed().set_fast();
        schema_builder.add_u64_field("year", num.clone());
        schema_builder.add_u64_field("month", num.clone());
        schema_builder.add_u64_field("day", num.clone());

        // Structured fields: one term per value, fast for filter + aggregation.
        let raw = TextOptions::default()
            .set_indexing_options(
                TextFieldIndexing::default()
                    .set_tokenizer(RAW_TOKENIZER_NAME)
                    .set_index_option(IndexRecordOption::Basic),
            )
            .set_fast(RAW_TOKENIZER_NAME);
        for name in [
            "court_s",
            "region_s",
            "cause_s",
            "case_type_s",
            "case_type_code_s",
            "procedure_s",
            "procedure_group_s",
            "procedure_kind_s",
            "source_s",
            "law_s",
            "court_code_s",
        ] {
            schema_builder.add_text_field(name, raw.clone());
        }

        // Days since 1970-01-01; -1 means unknown (kept, and countable).
        let signed = NumericOptions::default().set_indexed().set_fast();
        schema_builder.add_i64_field("judgment_days", signed.clone());
        schema_builder.add_i64_field("public_days", signed.clone());
        schema_builder.add_u64_field("case_year", num.clone());
        schema_builder.add_u64_field("case_seq", num.clone());
        schema_builder.add_u64_field("party_count", num.clone());
        schema_builder.add_u64_field("law_count", num.clone());
        schema_builder.add_u64_field("text_len", num);
        schema_builder.add_bool_field("has_text", FAST | INDEXED);
        schema_builder.add_bool_field("has_html", FAST | INDEXED);

        schema_builder.build()
    }

    pub fn index() -> tantivy::Result<tantivy::Index> {
        let path = std::path::Path::new(CONFIG.index_path.as_str());
        if !path.exists() {
            std::fs::create_dir(path).unwrap();
        }
        let schema = Self::schema();
        let index = tantivy::Index::open_or_create(MmapDirectory::open(path).unwrap(), schema)?;
        let stop_words = stop_words::get(stop_words::Language::Chinese);
        let custom_stop_words = include_str!("../stopwords.txt");
        let mut custom_stop_words: HashSet<String> = custom_stop_words
            .split_whitespace()
            .map(|x| x.to_string())
            .collect();
        custom_stop_words.extend(stop_words.iter().map(|x| x.to_string()));

        let jieba_tokenizer = tantivy_jieba::JiebaTokenizer::new();
        let tokenizer = TextAnalyzer::builder(jieba_tokenizer)
            .filter(StopWordFilter::remove(custom_stop_words))
            .filter(RemoveLongFilter::limit(40))
            .build();
        index.tokenizers().register("jieba", tokenizer);

        Ok(index)
    }

    pub fn searcher() -> tantivy::Result<Searcher> {
        let schema = Self::schema();

        let id = schema.get_field("id")?;
        let case_id = schema.get_field("case_id")?;
        let case_name = schema.get_field("case_name")?;
        let court = schema.get_field("court")?;
        let case_type = schema.get_field("case_type")?;
        let cause = schema.get_field("cause")?;
        let legal_basis = schema.get_field("legal_basis")?;
        let parties = schema.get_field("parties")?;
        let procedure = schema.get_field("procedure")?;
        let judgment_date = schema.get_field("judgment_date")?;
        let year = schema.get_field("year")?;
        let month = schema.get_field("month")?;
        let day = schema.get_field("day")?;
        let public_date = schema.get_field("public_date")?;
        let full_text = schema.get_field("full_text")?;

        let index = Self::index()?;
        let mut default_fields = vec![
            case_id,
            case_name,
            court,
            case_type,
            cause,
            legal_basis,
            parties,
            procedure,
            judgment_date,
            year,
            month,
            day,
            public_date,
        ];

        if CONFIG.index_with_full_text {
            default_fields.push(full_text);
        }

        let mut query_parser = QueryParser::for_index(&index, default_fields);

        query_parser.set_conjunction_by_default();
        query_parser.set_field_boost(case_id, 9.);
        query_parser.set_field_boost(case_name, 3.);

        let reader = index
            .reader_builder()
            .reload_policy(ReloadPolicy::OnCommitWithDelay)
            .try_into()?;

        let structured = StructuredFields::from_schema(&schema);

        Ok(Searcher {
            reader,
            query_parser,
            id,
            structured,
        })
    }
}

// StructuredFields::from_schema 的唯一实现住 search.rs（2026-12-30 两仓合一
// 对账：两侧实现语义全同——拒半解析＋同 23 字段解析，保留语料系一份）。

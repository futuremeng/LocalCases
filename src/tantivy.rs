use std::collections::HashSet;

use tantivy::{
    IndexReader, ReloadPolicy,
    directory::MmapDirectory,
    query::QueryParser,
    schema::{
        FAST, Field, INDEXED, IndexRecordOption, NumericOptions, STORED, Schema, SchemaBuilder,
        TextFieldIndexing, TextOptions,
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
/// used for terms aggregations (fast field). They deliberately sit next to the
/// jieba-tokenized v1 fields (`court`, `cause`, …) instead of replacing them, so
/// keyword search behavior — and therefore the existing result counts — stays
/// bit-for-bit identical.
pub struct StructuredFields {
    /// document id fast field (cursor pagination, sorting)
    pub id: Field,
    pub court: Field,
    pub region: Field,
    pub cause: Field,
    pub case_type: Field,
    pub case_type_code: Field,
    pub procedure: Field,
    pub procedure_group: Field,
    pub procedure_kind: Field,
    pub source: Field,
    pub law: Field,
    pub court_code: Field,

    pub year: Field,
    pub month: Field,
    pub day: Field,
    pub judgment_days: Field,
    pub public_days: Field,
    pub case_year: Field,
    pub case_seq: Field,
    pub party_count: Field,
    pub law_count: Field,
    pub text_len: Field,
    pub has_text: Field,
    /// whether the raw 全文 contains markup (`<p>`, `<br>`, …) that the renderer
    /// must escape rather than pass through
    pub has_html: Field,
}

pub struct Tan;
impl Tan {
    pub fn schema() -> Schema {
        if CONFIG.index_schema_version.unwrap_or(1) >= 2 {
            return Self::schema_v2();
        }
        Self::schema_v1()
    }

    fn schema_v1() -> Schema {
        let mut schema_builder = SchemaBuilder::default();

        let text_indexing = TextFieldIndexing::default()
            .set_tokenizer("jieba")
            .set_index_option(IndexRecordOption::WithFreqsAndPositions);
        let num_options = NumericOptions::default().set_indexed();
        let text_options_nostored = TextOptions::default().set_indexing_options(text_indexing);
        schema_builder.add_u64_field("id", STORED);
        schema_builder.add_text_field("case_id", text_options_nostored.clone());
        schema_builder.add_text_field("case_name", text_options_nostored.clone());
        schema_builder.add_text_field("court", text_options_nostored.clone());
        schema_builder.add_text_field("case_type", text_options_nostored.clone());
        schema_builder.add_text_field("procedure", text_options_nostored.clone());
        schema_builder.add_text_field("judgment_date", text_options_nostored.clone());
        schema_builder.add_u64_field("year", num_options.clone());
        schema_builder.add_u64_field("month", num_options.clone());
        schema_builder.add_u64_field("day", num_options);
        schema_builder.add_text_field("public_date", text_options_nostored.clone());
        schema_builder.add_text_field("parties", text_options_nostored.clone());
        schema_builder.add_text_field("cause", text_options_nostored.clone());

        schema_builder.add_text_field("legal_basis", text_options_nostored.clone());
        schema_builder.add_text_field("full_text", text_options_nostored);
        schema_builder.build()
    }

    /// Schema v2: everything v1 has (same names, same jieba analyzer, same
    /// boosts) plus raw+fast structured fields for filtering and aggregation.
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

impl StructuredFields {
    /// Resolve the structured field handles. Returns `None` when the index was
    /// built with schema v1 (no structured fields at all).
    pub fn from_schema(schema: &Schema) -> Option<StructuredFields> {
        let get = |name: &str| schema.get_field(name).ok();
        // A v1 index has none of these; refuse to half-resolve.
        for probe in [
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
            "judgment_days",
            "public_days",
            "case_year",
            "case_seq",
            "party_count",
            "law_count",
            "text_len",
            "has_text",
            "has_html",
        ] {
            if get(probe).is_none() {
                return None;
            }
        }
        Some(StructuredFields {
            id: get("id")?,
            court: get("court_s")?,
            region: get("region_s")?,
            cause: get("cause_s")?,
            case_type: get("case_type_s")?,
            case_type_code: get("case_type_code_s")?,
            procedure: get("procedure_s")?,
            procedure_group: get("procedure_group_s")?,
            procedure_kind: get("procedure_kind_s")?,
            source: get("source_s")?,
            law: get("law_s")?,
            court_code: get("court_code_s")?,
            year: get("year")?,
            month: get("month")?,
            day: get("day")?,
            judgment_days: get("judgment_days")?,
            public_days: get("public_days")?,
            case_year: get("case_year")?,
            case_seq: get("case_seq")?,
            party_count: get("party_count")?,
            law_count: get("law_count")?,
            text_len: get("text_len")?,
            has_text: get("has_text")?,
            has_html: get("has_html")?,
        })
    }
}

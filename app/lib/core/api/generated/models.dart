// dart format width=100
// GENERATED CODE - DO NOT MODIFY BY HAND.
// Source: openapi/kioku.openapi.json. Regenerate with `make app-client`
// (tool/gen_client.py).
//
// ignore_for_file: type=lint

import 'package:meta/meta.dart';

@immutable
class BookChapter {
  const BookChapter({
    required this.id,
    required this.idx,
    required this.title,
    required this.groupTitle,
    required this.charCount,
    required this.selected,
    required this.status,
    required this.durationMs,
    required this.chapterKey,
  });

  factory BookChapter.fromJson(Map<String, dynamic> json) => BookChapter(
    id: json['id'] as String,
    idx: (json['idx'] as num).toInt(),
    title: json['title'] as String,
    groupTitle: json['group_title'] == null ? null : json['group_title'] as String,
    charCount: json['char_count'] == null ? null : (json['char_count'] as num).toInt(),
    selected: json['selected'] as bool,
    status: json['status'] == null ? null : ChapterAudioStatus.fromJson(json['status'] as String),
    durationMs: json['duration_ms'] == null ? null : (json['duration_ms'] as num).toInt(),
    chapterKey: json['chapter_key'] == null ? null : json['chapter_key'] as String,
  );

  final String id;

  final int idx;

  final String title;

  final String? groupTitle;

  final int? charCount;

  /// Review-screen default: false for front/back matter (cover, title page, copyright/licence, colophon, table of contents, about-this-ebook pages)
  final bool selected;

  /// In the default render; null if none
  final ChapterAudioStatus? status;

  final int? durationMs;

  final String? chapterKey;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'idx': idx,
    'title': title,
    'group_title': groupTitle,
    'char_count': charCount,
    'selected': selected,
    'status': status == null ? null : status!.toJson(),
    'duration_ms': durationMs,
    'chapter_key': chapterKey,
  };

  @override
  String toString() => 'BookChapter(…)';
}

@immutable
class BookDetail {
  const BookDetail({
    required this.id,
    required this.status,
    required this.format,
    required this.title,
    required this.authors,
    required this.language,
    required this.coverUrl,
    required this.description,
    required this.publisher,
    required this.publishedYear,
    required this.isbn,
    required this.series,
    required this.seriesIndex,
    required this.tags,
    required this.spokenTitle,
    required this.sizeBytes,
    required this.metadataExtracted,
    required this.metadataConfirmedAt,
    required this.createdAt,
    required this.updatedAt,
    required this.defaultRenderId,
    required this.chapters,
    required this.renders,
    required this.ttsChars,
    required this.estimatedTtsCredits,
  });

  factory BookDetail.fromJson(Map<String, dynamic> json) => BookDetail(
    id: json['id'] as String,
    status: BookStatus.fromJson(json['status'] as String),
    format: BookFormat.fromJson(json['format'] as String),
    title: json['title'] as String,
    authors: (json['authors'] as List<dynamic>).map((e) => e as String).toList(),
    language: json['language'] as String,
    coverUrl: json['cover_url'] == null ? null : json['cover_url'] as String,
    description: json['description'] == null ? null : json['description'] as String,
    publisher: json['publisher'] == null ? null : json['publisher'] as String,
    publishedYear: json['published_year'] == null ? null : (json['published_year'] as num).toInt(),
    isbn: json['isbn'] == null ? null : json['isbn'] as String,
    series: json['series'] == null ? null : json['series'] as String,
    seriesIndex: json['series_index'] == null ? null : (json['series_index'] as num).toDouble(),
    tags: (json['tags'] as List<dynamic>).map((e) => e as String).toList(),
    spokenTitle: json['spoken_title'] == null ? null : json['spoken_title'] as String,
    sizeBytes: json['size_bytes'] == null ? null : (json['size_bytes'] as num).toInt(),
    metadataExtracted: json['metadata_extracted'] == null
        ? null
        : Map<String, Object?>.from(json['metadata_extracted'] as Map),
    metadataConfirmedAt: json['metadata_confirmed_at'] == null
        ? null
        : DateTime.parse(json['metadata_confirmed_at'] as String),
    createdAt: DateTime.parse(json['created_at'] as String),
    updatedAt: DateTime.parse(json['updated_at'] as String),
    defaultRenderId: json['default_render_id'] == null ? null : json['default_render_id'] as String,
    chapters: (json['chapters'] as List<dynamic>)
        .map((e) => BookChapter.fromJson(e as Map<String, dynamic>))
        .toList(),
    renders: (json['renders'] as List<dynamic>)
        .map((e) => BookRender.fromJson(e as Map<String, dynamic>))
        .toList(),
    ttsChars: (json['tts_chars'] as num).toInt(),
    estimatedTtsCredits: (json['estimated_tts_credits'] as Map<String, dynamic>).map(
      (k, e) => MapEntry(k, (e as num).toDouble()),
    ),
  );

  final String id;

  final BookStatus status;

  final BookFormat format;

  final String title;

  final List<String> authors;

  final String language;

  /// Presigned GET, valid 1 hour
  final String? coverUrl;

  final String? description;

  final String? publisher;

  final int? publishedYear;

  final String? isbn;

  final String? series;

  final double? seriesIndex;

  final List<String> tags;

  final String? spokenTitle;

  final int? sizeBytes;

  /// Values read from the file
  final Map<String, Object?>? metadataExtracted;

  final DateTime? metadataConfirmedAt;

  final DateTime createdAt;

  final DateTime updatedAt;

  final String? defaultRenderId;

  final List<BookChapter> chapters;

  final List<BookRender> renders;

  /// Characters a render of the whole book sends to TTS
  final int ttsChars;

  /// TTS provider credits a full render would cost, by voice engine (e.g. elevenlabs: 0.4 per character; 0 for self-hosted engines). Show the one of the chosen voice before confirming; already cached audio is not billed again.
  final Map<String, double> estimatedTtsCredits;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'status': status.toJson(),
    'format': format.toJson(),
    'title': title,
    'authors': authors,
    'language': language,
    'cover_url': coverUrl,
    'description': description,
    'publisher': publisher,
    'published_year': publishedYear,
    'isbn': isbn,
    'series': series,
    'series_index': seriesIndex,
    'tags': tags,
    'spoken_title': spokenTitle,
    'size_bytes': sizeBytes,
    'metadata_extracted': metadataExtracted,
    'metadata_confirmed_at': metadataConfirmedAt == null
        ? null
        : metadataConfirmedAt!.toUtc().toIso8601String(),
    'created_at': createdAt.toUtc().toIso8601String(),
    'updated_at': updatedAt.toUtc().toIso8601String(),
    'default_render_id': defaultRenderId,
    'chapters': chapters.map((e) => e.toJson()).toList(),
    'renders': renders.map((e) => e.toJson()).toList(),
    'tts_chars': ttsChars,
    'estimated_tts_credits': estimatedTtsCredits,
  };

  @override
  String toString() => 'BookDetail(…)';
}

enum BookFormat {
  epub('epub'),
  pdf('pdf'),
  txt('txt'),

  /// A value this app version does not know (the backend is newer).
  unknown('');

  const BookFormat(this.value);

  final String value;

  static BookFormat fromJson(String json) =>
      values.firstWhere((e) => e != unknown && e.value == json, orElse: () => unknown);

  String toJson() {
    if (this == unknown) throw StateError('cannot send BookFormat.unknown');
    return value;
  }
}

@immutable
class BookInitRequest {
  const BookInitRequest({
    required this.sha256,
    required this.filename,
    required this.sizeBytes,
    this.contentType,
    this.explicitNulls = const {},
  });

  factory BookInitRequest.fromJson(Map<String, dynamic> json) => BookInitRequest(
    sha256: json['sha256'] as String,
    filename: json['filename'] as String,
    sizeBytes: (json['size_bytes'] as num).toInt(),
    contentType: json['content_type'] == null ? null : json['content_type'] as String,
  );

  /// sha256 of the file, hex
  final String sha256;

  /// The extension (.epub, .pdf, .txt) gives the format
  final String filename;

  final int sizeBytes;

  /// MIME type, used only when the file name has no known extension
  final String? contentType;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'sha256': sha256,
    'filename': filename,
    'size_bytes': sizeBytes,
    if (contentType != null)
      'content_type': contentType!
    else if (explicitNulls.contains('content_type'))
      'content_type': null,
  };

  @override
  String toString() => 'BookInitRequest(…)';
}

@immutable
class BookInitResponse {
  const BookInitResponse({required this.book, required this.upload});

  factory BookInitResponse.fromJson(Map<String, dynamic> json) => BookInitResponse(
    book: BookOut.fromJson(json['book'] as Map<String, dynamic>),
    upload: json['upload'] == null
        ? null
        : UploadTarget.fromJson(json['upload'] as Map<String, dynamic>),
  );

  final BookOut book;

  /// null when the file is already on the server (duplicate sha256)
  final UploadTarget? upload;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'book': book.toJson(),
    'upload': upload == null ? null : upload!.toJson(),
  };

  @override
  String toString() => 'BookInitResponse(…)';
}

@immutable
class BookOut {
  const BookOut({
    required this.id,
    required this.status,
    required this.format,
    required this.title,
    required this.authors,
    required this.language,
    required this.coverUrl,
    required this.description,
    required this.publisher,
    required this.publishedYear,
    required this.isbn,
    required this.series,
    required this.seriesIndex,
    required this.tags,
    required this.spokenTitle,
    required this.sizeBytes,
    required this.metadataExtracted,
    required this.metadataConfirmedAt,
    required this.createdAt,
    required this.updatedAt,
  });

  factory BookOut.fromJson(Map<String, dynamic> json) => BookOut(
    id: json['id'] as String,
    status: BookStatus.fromJson(json['status'] as String),
    format: BookFormat.fromJson(json['format'] as String),
    title: json['title'] as String,
    authors: (json['authors'] as List<dynamic>).map((e) => e as String).toList(),
    language: json['language'] as String,
    coverUrl: json['cover_url'] == null ? null : json['cover_url'] as String,
    description: json['description'] == null ? null : json['description'] as String,
    publisher: json['publisher'] == null ? null : json['publisher'] as String,
    publishedYear: json['published_year'] == null ? null : (json['published_year'] as num).toInt(),
    isbn: json['isbn'] == null ? null : json['isbn'] as String,
    series: json['series'] == null ? null : json['series'] as String,
    seriesIndex: json['series_index'] == null ? null : (json['series_index'] as num).toDouble(),
    tags: (json['tags'] as List<dynamic>).map((e) => e as String).toList(),
    spokenTitle: json['spoken_title'] == null ? null : json['spoken_title'] as String,
    sizeBytes: json['size_bytes'] == null ? null : (json['size_bytes'] as num).toInt(),
    metadataExtracted: json['metadata_extracted'] == null
        ? null
        : Map<String, Object?>.from(json['metadata_extracted'] as Map),
    metadataConfirmedAt: json['metadata_confirmed_at'] == null
        ? null
        : DateTime.parse(json['metadata_confirmed_at'] as String),
    createdAt: DateTime.parse(json['created_at'] as String),
    updatedAt: DateTime.parse(json['updated_at'] as String),
  );

  final String id;

  final BookStatus status;

  final BookFormat format;

  final String title;

  final List<String> authors;

  final String language;

  /// Presigned GET, valid 1 hour
  final String? coverUrl;

  final String? description;

  final String? publisher;

  final int? publishedYear;

  final String? isbn;

  final String? series;

  final double? seriesIndex;

  final List<String> tags;

  final String? spokenTitle;

  final int? sizeBytes;

  /// Values read from the file
  final Map<String, Object?>? metadataExtracted;

  final DateTime? metadataConfirmedAt;

  final DateTime createdAt;

  final DateTime updatedAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'status': status.toJson(),
    'format': format.toJson(),
    'title': title,
    'authors': authors,
    'language': language,
    'cover_url': coverUrl,
    'description': description,
    'publisher': publisher,
    'published_year': publishedYear,
    'isbn': isbn,
    'series': series,
    'series_index': seriesIndex,
    'tags': tags,
    'spoken_title': spokenTitle,
    'size_bytes': sizeBytes,
    'metadata_extracted': metadataExtracted,
    'metadata_confirmed_at': metadataConfirmedAt == null
        ? null
        : metadataConfirmedAt!.toUtc().toIso8601String(),
    'created_at': createdAt.toUtc().toIso8601String(),
    'updated_at': updatedAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'BookOut(…)';
}

@immutable
class BookPreviewOut {
  const BookPreviewOut({required this.bookId, required this.format, required this.chapters});

  factory BookPreviewOut.fromJson(Map<String, dynamic> json) => BookPreviewOut(
    bookId: json['book_id'] as String,
    format: BookFormat.fromJson(json['format'] as String),
    chapters: (json['chapters'] as List<dynamic>)
        .map((e) => ChapterPreviewOut.fromJson(e as Map<String, dynamic>))
        .toList(),
  );

  final String bookId;

  final BookFormat format;

  final List<ChapterPreviewOut> chapters;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'book_id': bookId,
    'format': format.toJson(),
    'chapters': chapters.map((e) => e.toJson()).toList(),
  };

  @override
  String toString() => 'BookPreviewOut(…)';
}

@immutable
class BookRender {
  const BookRender({
    required this.id,
    required this.voiceId,
    required this.voiceName,
    required this.isDefault,
    required this.paused,
    required this.cancelled,
  });

  factory BookRender.fromJson(Map<String, dynamic> json) => BookRender(
    id: json['id'] as String,
    voiceId: json['voice_id'] as String,
    voiceName: json['voice_name'] as String,
    isDefault: json['is_default'] as bool,
    paused: json['paused'] as bool,
    cancelled: json['cancelled'] as bool,
  );

  final String id;

  final String voiceId;

  final String voiceName;

  final bool isDefault;

  final bool paused;

  final bool cancelled;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'voice_id': voiceId,
    'voice_name': voiceName,
    'is_default': isDefault,
    'paused': paused,
    'cancelled': cancelled,
  };

  @override
  String toString() => 'BookRender(…)';
}

enum BookStatus {
  uploading('uploading'),
  uploaded('uploaded'),
  review('review'),
  ready('ready'),
  failed('failed'),

  /// A value this app version does not know (the backend is newer).
  unknown('');

  const BookStatus(this.value);

  final String value;

  static BookStatus fromJson(String json) =>
      values.firstWhere((e) => e != unknown && e.value == json, orElse: () => unknown);

  String toJson() {
    if (this == unknown) throw StateError('cannot send BookStatus.unknown');
    return value;
  }
}

/// Only the fields present are changed; send null to clear an optional field.
@immutable
class BookUpdate {
  const BookUpdate({
    this.title,
    this.authors,
    this.language,
    this.series,
    this.seriesIndex,
    this.description,
    this.publisher,
    this.publishedYear,
    this.isbn,
    this.tags,
    this.spokenTitle,
    this.explicitNulls = const {},
  });

  factory BookUpdate.fromJson(Map<String, dynamic> json) => BookUpdate(
    title: json['title'] == null ? null : json['title'] as String,
    authors: json['authors'] == null
        ? null
        : (json['authors'] as List<dynamic>).map((e) => e as String).toList(),
    language: json['language'] == null ? null : json['language'] as String,
    series: json['series'] == null ? null : json['series'] as String,
    seriesIndex: json['series_index'] == null ? null : (json['series_index'] as num).toDouble(),
    description: json['description'] == null ? null : json['description'] as String,
    publisher: json['publisher'] == null ? null : json['publisher'] as String,
    publishedYear: json['published_year'] == null ? null : (json['published_year'] as num).toInt(),
    isbn: json['isbn'] == null ? null : json['isbn'] as String,
    tags: json['tags'] == null
        ? null
        : (json['tags'] as List<dynamic>).map((e) => e as String).toList(),
    spokenTitle: json['spoken_title'] == null ? null : json['spoken_title'] as String,
  );

  final String? title;

  final List<String>? authors;

  final String? language;

  final String? series;

  final double? seriesIndex;

  final String? description;

  final String? publisher;

  final int? publishedYear;

  final String? isbn;

  final List<String>? tags;

  final String? spokenTitle;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    if (title != null) 'title': title! else if (explicitNulls.contains('title')) 'title': null,
    if (authors != null)
      'authors': authors!
    else if (explicitNulls.contains('authors'))
      'authors': null,
    if (language != null)
      'language': language!
    else if (explicitNulls.contains('language'))
      'language': null,
    if (series != null) 'series': series! else if (explicitNulls.contains('series')) 'series': null,
    if (seriesIndex != null)
      'series_index': seriesIndex!
    else if (explicitNulls.contains('series_index'))
      'series_index': null,
    if (description != null)
      'description': description!
    else if (explicitNulls.contains('description'))
      'description': null,
    if (publisher != null)
      'publisher': publisher!
    else if (explicitNulls.contains('publisher'))
      'publisher': null,
    if (publishedYear != null)
      'published_year': publishedYear!
    else if (explicitNulls.contains('published_year'))
      'published_year': null,
    if (isbn != null) 'isbn': isbn! else if (explicitNulls.contains('isbn')) 'isbn': null,
    if (tags != null) 'tags': tags! else if (explicitNulls.contains('tags')) 'tags': null,
    if (spokenTitle != null)
      'spoken_title': spokenTitle!
    else if (explicitNulls.contains('spoken_title'))
      'spoken_title': null,
  };

  @override
  String toString() => 'BookUpdate(…)';
}

@immutable
class BookUpdateResponse {
  const BookUpdateResponse({required this.book, required this.resegment});

  factory BookUpdateResponse.fromJson(Map<String, dynamic> json) => BookUpdateResponse(
    book: BookOut.fromJson(json['book'] as Map<String, dynamic>),
    resegment: json['resegment'] == null
        ? null
        : ResegmentOut.fromJson(json['resegment'] as Map<String, dynamic>),
  );

  final BookOut book;

  /// Set when the edit changed the spoken text (language, title, authors)
  final ResegmentOut? resegment;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'book': book.toJson(),
    'resegment': resegment == null ? null : resegment!.toJson(),
  };

  @override
  String toString() => 'BookUpdateResponse(…)';
}

@immutable
class BookmarkIn {
  const BookmarkIn({
    this.id,
    required this.chapterId,
    required this.positionMs,
    this.note,
    this.explicitNulls = const {},
  });

  factory BookmarkIn.fromJson(Map<String, dynamic> json) => BookmarkIn(
    id: json['id'] == null ? null : json['id'] as String,
    chapterId: json['chapter_id'] as String,
    positionMs: (json['position_ms'] as num).toInt(),
    note: json['note'] == null ? null : json['note'] as String,
  );

  /// Client-generated id: re-sending the same id returns the stored bookmark
  final String? id;

  final String chapterId;

  final int positionMs;

  final String? note;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    if (id != null) 'id': id! else if (explicitNulls.contains('id')) 'id': null,
    'chapter_id': chapterId,
    'position_ms': positionMs,
    if (note != null) 'note': note! else if (explicitNulls.contains('note')) 'note': null,
  };

  @override
  String toString() => 'BookmarkIn(…)';
}

@immutable
class BookmarkOut {
  const BookmarkOut({
    required this.id,
    required this.bookId,
    required this.chapterId,
    required this.positionMs,
    required this.note,
    required this.createdAt,
  });

  factory BookmarkOut.fromJson(Map<String, dynamic> json) => BookmarkOut(
    id: json['id'] as String,
    bookId: json['book_id'] as String,
    chapterId: json['chapter_id'] as String,
    positionMs: (json['position_ms'] as num).toInt(),
    note: json['note'] == null ? null : json['note'] as String,
    createdAt: DateTime.parse(json['created_at'] as String),
  );

  final String id;

  final String bookId;

  final String chapterId;

  final int positionMs;

  final String? note;

  final DateTime createdAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'book_id': bookId,
    'chapter_id': chapterId,
    'position_ms': positionMs,
    'note': note,
    'created_at': createdAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'BookmarkOut(…)';
}

enum ChapterAudioStatus {
  pending('pending'),
  synthesizing('synthesizing'),
  assembling('assembling'),
  done('done'),
  stale('stale'),
  failed('failed'),

  /// A value this app version does not know (the backend is newer).
  unknown('');

  const ChapterAudioStatus(this.value);

  final String value;

  static ChapterAudioStatus fromJson(String json) =>
      values.firstWhere((e) => e != unknown && e.value == json, orElse: () => unknown);

  String toJson() {
    if (this == unknown) throw StateError('cannot send ChapterAudioStatus.unknown');
    return value;
  }
}

@immutable
class ChapterAudioUrls {
  const ChapterAudioUrls({
    required this.audioUrl,
    required this.timingsUrl,
    required this.chapterKey,
    required this.durationMs,
    required this.expiresAt,
  });

  factory ChapterAudioUrls.fromJson(Map<String, dynamic> json) => ChapterAudioUrls(
    audioUrl: json['audio_url'] as String,
    timingsUrl: json['timings_url'] as String,
    chapterKey: json['chapter_key'] as String,
    durationMs: json['duration_ms'] == null ? null : (json['duration_ms'] as num).toInt(),
    expiresAt: DateTime.parse(json['expires_at'] as String),
  );

  /// Presigned GET of the .m4a (HTTP Range supported)
  final String audioUrl;

  /// Presigned GET of the .timings.json
  final String timingsUrl;

  final String chapterKey;

  final int? durationMs;

  final DateTime expiresAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'audio_url': audioUrl,
    'timings_url': timingsUrl,
    'chapter_key': chapterKey,
    'duration_ms': durationMs,
    'expires_at': expiresAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'ChapterAudioUrls(…)';
}

@immutable
class ChapterPreviewOut {
  const ChapterPreviewOut({
    required this.id,
    required this.idx,
    required this.title,
    required this.groupTitle,
    required this.charCount,
    required this.text,
    required this.truncated,
  });

  factory ChapterPreviewOut.fromJson(Map<String, dynamic> json) => ChapterPreviewOut(
    id: json['id'] as String,
    idx: (json['idx'] as num).toInt(),
    title: json['title'] as String,
    groupTitle: json['group_title'] == null ? null : json['group_title'] as String,
    charCount: json['char_count'] == null ? null : (json['char_count'] as num).toInt(),
    text: json['text'] as String,
    truncated: json['truncated'] as bool,
  );

  final String id;

  final int idx;

  final String title;

  final String? groupTitle;

  final int? charCount;

  /// First characters of the display text; paragraphs split by \n
  final String text;

  /// The chapter has more text than shown
  final bool truncated;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'idx': idx,
    'title': title,
    'group_title': groupTitle,
    'char_count': charCount,
    'text': text,
    'truncated': truncated,
  };

  @override
  String toString() => 'ChapterPreviewOut(…)';
}

@immutable
class ChapterPrioritized {
  const ChapterPrioritized({
    required this.status,
    required this.jobsReprioritized,
    required this.jobEnqueued,
  });

  factory ChapterPrioritized.fromJson(Map<String, dynamic> json) => ChapterPrioritized(
    status: ChapterAudioStatus.fromJson(json['status'] as String),
    jobsReprioritized: (json['jobs_reprioritized'] as num).toInt(),
    jobEnqueued: json['job_enqueued'] as bool,
  );

  final ChapterAudioStatus status;

  final int jobsReprioritized;

  final bool jobEnqueued;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'status': status.toJson(),
    'jobs_reprioritized': jobsReprioritized,
    'job_enqueued': jobEnqueued,
  };

  @override
  String toString() => 'ChapterPrioritized(…)';
}

@immutable
class ChapterTextOut {
  const ChapterTextOut({
    required this.chapterId,
    required this.bookId,
    required this.idx,
    required this.title,
    required this.segments,
  });

  factory ChapterTextOut.fromJson(Map<String, dynamic> json) => ChapterTextOut(
    chapterId: json['chapter_id'] as String,
    bookId: json['book_id'] as String,
    idx: (json['idx'] as num).toInt(),
    title: json['title'] as String,
    segments: (json['segments'] as List<dynamic>)
        .map((e) => SegmentTextOut.fromJson(e as Map<String, dynamic>))
        .toList(),
  );

  final String chapterId;

  final String bookId;

  final int idx;

  final String title;

  final List<SegmentTextOut> segments;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'chapter_id': chapterId,
    'book_id': bookId,
    'idx': idx,
    'title': title,
    'segments': segments.map((e) => e.toJson()).toList(),
  };

  @override
  String toString() => 'ChapterTextOut(…)';
}

@immutable
class ConfirmRequest {
  const ConfirmRequest({required this.voiceId});

  factory ConfirmRequest.fromJson(Map<String, dynamic> json) =>
      ConfirmRequest(voiceId: json['voice_id'] as String);

  final String voiceId;

  Map<String, dynamic> toJson() => <String, dynamic>{'voice_id': voiceId};

  @override
  String toString() => 'ConfirmRequest(…)';
}

@immutable
class ConfirmResponse {
  const ConfirmResponse({required this.renderId});

  factory ConfirmResponse.fromJson(Map<String, dynamic> json) =>
      ConfirmResponse(renderId: json['render_id'] as String);

  final String renderId;

  Map<String, dynamic> toJson() => <String, dynamic>{'render_id': renderId};

  @override
  String toString() => 'ConfirmResponse(…)';
}

@immutable
class DeviceOut {
  const DeviceOut({
    required this.id,
    required this.name,
    required this.lastSeenAt,
    required this.hasPushToken,
    required this.isCurrent,
  });

  factory DeviceOut.fromJson(Map<String, dynamic> json) => DeviceOut(
    id: json['id'] as String,
    name: json['name'] == null ? null : json['name'] as String,
    lastSeenAt: json['last_seen_at'] == null
        ? null
        : DateTime.parse(json['last_seen_at'] as String),
    hasPushToken: json['has_push_token'] as bool,
    isCurrent: json['is_current'] as bool,
  );

  final String id;

  final String? name;

  final DateTime? lastSeenAt;

  final bool hasPushToken;

  final bool isCurrent;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'name': name,
    'last_seen_at': lastSeenAt == null ? null : lastSeenAt!.toUtc().toIso8601String(),
    'has_push_token': hasPushToken,
    'is_current': isCurrent,
  };

  @override
  String toString() => 'DeviceOut(…)';
}

/// Response model for documenting error responses in OpenAPI.
@immutable
class ErrorBody {
  const ErrorBody({required this.error});

  factory ErrorBody.fromJson(Map<String, dynamic> json) =>
      ErrorBody(error: ErrorDetail.fromJson(json['error'] as Map<String, dynamic>));

  final ErrorDetail error;

  Map<String, dynamic> toJson() => <String, dynamic>{'error': error.toJson()};

  @override
  String toString() => 'ErrorBody(…)';
}

@immutable
class ErrorDetail {
  const ErrorDetail({
    required this.code,
    required this.message,
    this.details,
    this.explicitNulls = const {},
  });

  factory ErrorDetail.fromJson(Map<String, dynamic> json) => ErrorDetail(
    code: json['code'] as String,
    message: json['message'] as String,
    details: json['details'] == null
        ? null
        : (json['details'] as List<dynamic>)
              .map((e) => Map<String, Object?>.from(e as Map))
              .toList(),
  );

  final String code;

  final String message;

  final List<Map<String, Object?>>? details;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'code': code,
    'message': message,
    if (details != null)
      'details': details!
    else if (explicitNulls.contains('details'))
      'details': null,
  };

  @override
  String toString() => 'ErrorDetail(…)';
}

/// p10-p90 range of ``eta_done`` from the last 50 measured chapters.
@immutable
class EtaRangeOut {
  const EtaRangeOut({
    required this.low,
    required this.high,
    required this.lowRemainingS,
    required this.highRemainingS,
  });

  factory EtaRangeOut.fromJson(Map<String, dynamic> json) => EtaRangeOut(
    low: DateTime.parse(json['low'] as String),
    high: DateTime.parse(json['high'] as String),
    lowRemainingS: (json['low_remaining_s'] as num).toInt(),
    highRemainingS: (json['high_remaining_s'] as num).toInt(),
  );

  final DateTime low;

  final DateTime high;

  /// Rounded like eta_remaining_s
  final int lowRemainingS;

  final int highRemainingS;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'low': low.toUtc().toIso8601String(),
    'high': high.toUtc().toIso8601String(),
    'low_remaining_s': lowRemainingS,
    'high_remaining_s': highRemainingS,
  };

  @override
  String toString() => 'EtaRangeOut(…)';
}

/// Metadata Open Library has for the ISBN. Never applied automatically: send the fields
/// the user accepts to ``PATCH /books/{id}`` (same names and limits).
@immutable
class IsbnSuggestion {
  const IsbnSuggestion({
    required this.isbn,
    required this.title,
    required this.authors,
    required this.publisher,
    required this.publishedYear,
    required this.language,
    required this.description,
    required this.series,
    required this.tags,
    required this.coverUrl,
    required this.sourceUrl,
  });

  factory IsbnSuggestion.fromJson(Map<String, dynamic> json) => IsbnSuggestion(
    isbn: json['isbn'] as String,
    title: json['title'] == null ? null : json['title'] as String,
    authors: (json['authors'] as List<dynamic>).map((e) => e as String).toList(),
    publisher: json['publisher'] == null ? null : json['publisher'] as String,
    publishedYear: json['published_year'] == null ? null : (json['published_year'] as num).toInt(),
    language: json['language'] == null ? null : json['language'] as String,
    description: json['description'] == null ? null : json['description'] as String,
    series: json['series'] == null ? null : json['series'] as String,
    tags: (json['tags'] as List<dynamic>).map((e) => e as String).toList(),
    coverUrl: json['cover_url'] == null ? null : json['cover_url'] as String,
    sourceUrl: json['source_url'] as String,
  );

  /// ISBN-13
  final String isbn;

  final String? title;

  final List<String> authors;

  final String? publisher;

  final int? publishedYear;

  final String? language;

  final String? description;

  final String? series;

  final List<String> tags;

  /// Open Library cover image (download to apply)
  final String? coverUrl;

  final String sourceUrl;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'isbn': isbn,
    'title': title,
    'authors': authors,
    'publisher': publisher,
    'published_year': publishedYear,
    'language': language,
    'description': description,
    'series': series,
    'tags': tags,
    'cover_url': coverUrl,
    'source_url': sourceUrl,
  };

  @override
  String toString() => 'IsbnSuggestion(…)';
}

@immutable
class IsbnSuggestionsOut {
  const IsbnSuggestionsOut({
    required this.isbn,
    this.source = 'openlibrary',
    required this.suggestion,
  });

  factory IsbnSuggestionsOut.fromJson(Map<String, dynamic> json) => IsbnSuggestionsOut(
    isbn: json['isbn'] as String,
    source: json['source'] == null ? 'openlibrary' : json['source'] as String,
    suggestion: json['suggestion'] == null
        ? null
        : IsbnSuggestion.fromJson(json['suggestion'] as Map<String, dynamic>),
  );

  /// The ISBN looked up, normalised to ISBN-13
  final String isbn;

  final String source;

  /// null: Open Library does not know it
  final IsbnSuggestion? suggestion;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'isbn': isbn,
    'source': source,
    'suggestion': suggestion == null ? null : suggestion!.toJson(),
  };

  @override
  String toString() => 'IsbnSuggestionsOut(…)';
}

@immutable
class LexiconEntry {
  const LexiconEntry({required this.term, required this.spoken});

  factory LexiconEntry.fromJson(Map<String, dynamic> json) =>
      LexiconEntry(term: json['term'] as String, spoken: json['spoken'] as String);

  /// Text to replace (case-sensitive, whole words)
  final String term;

  /// How to read it
  final String spoken;

  Map<String, dynamic> toJson() => <String, dynamic>{'term': term, 'spoken': spoken};

  @override
  String toString() => 'LexiconEntry(…)';
}

@immutable
class LexiconOut {
  const LexiconOut({required this.bookId, required this.entries});

  factory LexiconOut.fromJson(Map<String, dynamic> json) => LexiconOut(
    bookId: json['book_id'] == null ? null : json['book_id'] as String,
    entries: (json['entries'] as List<dynamic>)
        .map((e) => LexiconEntry.fromJson(e as Map<String, dynamic>))
        .toList(),
  );

  final String? bookId;

  final List<LexiconEntry> entries;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'book_id': bookId,
    'entries': entries.map((e) => e.toJson()).toList(),
  };

  @override
  String toString() => 'LexiconOut(…)';
}

@immutable
class LexiconPut {
  const LexiconPut({this.bookId, required this.entries, this.explicitNulls = const {}});

  factory LexiconPut.fromJson(Map<String, dynamic> json) => LexiconPut(
    bookId: json['book_id'] == null ? null : json['book_id'] as String,
    entries: (json['entries'] as List<dynamic>)
        .map((e) => LexiconEntry.fromJson(e as Map<String, dynamic>))
        .toList(),
  );

  /// Book whose own entries are replaced; null = global entries
  final String? bookId;

  final List<LexiconEntry> entries;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    if (bookId != null)
      'book_id': bookId!
    else if (explicitNulls.contains('book_id'))
      'book_id': null,
    'entries': entries.map((e) => e.toJson()).toList(),
  };

  @override
  String toString() => 'LexiconPut(…)';
}

@immutable
class LexiconPutResponse {
  const LexiconPutResponse({
    required this.bookId,
    required this.entries,
    required this.booksQueued,
  });

  factory LexiconPutResponse.fromJson(Map<String, dynamic> json) => LexiconPutResponse(
    bookId: json['book_id'] == null ? null : json['book_id'] as String,
    entries: (json['entries'] as List<dynamic>)
        .map((e) => LexiconEntry.fromJson(e as Map<String, dynamic>))
        .toList(),
    booksQueued: (json['books_queued'] as num).toInt(),
  );

  final String? bookId;

  final List<LexiconEntry> entries;

  /// Books queued for a background resegment; a ``book_resegmented`` event follows for each, then affected rendered chapters are re-rendered
  final int booksQueued;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'book_id': bookId,
    'entries': entries.map((e) => e.toJson()).toList(),
    'books_queued': booksQueued,
  };

  @override
  String toString() => 'LexiconPutResponse(…)';
}

@immutable
class LibraryBook {
  const LibraryBook({
    required this.id,
    required this.title,
    required this.authors,
    required this.coverUrl,
    required this.status,
    required this.series,
    required this.seriesIndex,
    required this.tags,
    required this.createdAt,
    required this.defaultRender,
    required this.progress,
  });

  factory LibraryBook.fromJson(Map<String, dynamic> json) => LibraryBook(
    id: json['id'] as String,
    title: json['title'] as String,
    authors: (json['authors'] as List<dynamic>).map((e) => e as String).toList(),
    coverUrl: json['cover_url'] == null ? null : json['cover_url'] as String,
    status: BookStatus.fromJson(json['status'] as String),
    series: json['series'] == null ? null : json['series'] as String,
    seriesIndex: json['series_index'] == null ? null : (json['series_index'] as num).toDouble(),
    tags: (json['tags'] as List<dynamic>).map((e) => e as String).toList(),
    createdAt: DateTime.parse(json['created_at'] as String),
    defaultRender: json['default_render'] == null
        ? null
        : RenderSummary.fromJson(json['default_render'] as Map<String, dynamic>),
    progress: json['progress'] == null
        ? null
        : ListeningProgress.fromJson(json['progress'] as Map<String, dynamic>),
  );

  final String id;

  final String title;

  final List<String> authors;

  final String? coverUrl;

  final BookStatus status;

  final String? series;

  final double? seriesIndex;

  final List<String> tags;

  final DateTime createdAt;

  final RenderSummary? defaultRender;

  final ListeningProgress? progress;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'title': title,
    'authors': authors,
    'cover_url': coverUrl,
    'status': status.toJson(),
    'series': series,
    'series_index': seriesIndex,
    'tags': tags,
    'created_at': createdAt.toUtc().toIso8601String(),
    'default_render': defaultRender == null ? null : defaultRender!.toJson(),
    'progress': progress == null ? null : progress!.toJson(),
  };

  @override
  String toString() => 'LibraryBook(…)';
}

@immutable
class ListeningProgress {
  const ListeningProgress({
    required this.chapterId,
    required this.positionMs,
    required this.finished,
    required this.updatedAt,
  });

  factory ListeningProgress.fromJson(Map<String, dynamic> json) => ListeningProgress(
    chapterId: json['chapter_id'] as String,
    positionMs: (json['position_ms'] as num).toInt(),
    finished: json['finished'] as bool,
    updatedAt: DateTime.parse(json['updated_at'] as String),
  );

  final String chapterId;

  final int positionMs;

  final bool finished;

  final DateTime updatedAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'chapter_id': chapterId,
    'position_ms': positionMs,
    'finished': finished,
    'updated_at': updatedAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'ListeningProgress(…)';
}

@immutable
class LoginRequest {
  const LoginRequest({
    required this.username,
    required this.password,
    this.totp,
    this.deviceName,
    this.installId,
    this.explicitNulls = const {},
  });

  factory LoginRequest.fromJson(Map<String, dynamic> json) => LoginRequest(
    username: json['username'] as String,
    password: json['password'] as String,
    totp: json['totp'] == null ? null : json['totp'] as String,
    deviceName: json['device_name'] == null ? null : json['device_name'] as String,
    installId: json['install_id'] == null ? null : json['install_id'] as String,
  );

  final String username;

  final String password;

  /// 6-digit code if enabled
  final String? totp;

  final String? deviceName;

  /// Stable id of this app installation (e.g. a UUID kept in app storage). Logging in again from the same installation reuses its device instead of adding one.
  final String? installId;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'username': username,
    'password': password,
    if (totp != null) 'totp': totp! else if (explicitNulls.contains('totp')) 'totp': null,
    if (deviceName != null)
      'device_name': deviceName!
    else if (explicitNulls.contains('device_name'))
      'device_name': null,
    if (installId != null)
      'install_id': installId!
    else if (explicitNulls.contains('install_id'))
      'install_id': null,
  };

  @override
  String toString() => 'LoginRequest(…)';
}

enum NotificationMode {
  milestones('milestones'),
  everyChapter('every_chapter'),
  off('off'),

  /// A value this app version does not know (the backend is newer).
  unknown('');

  const NotificationMode(this.value);

  final String value;

  static NotificationMode fromJson(String json) =>
      values.firstWhere((e) => e != unknown && e.value == json, orElse: () => unknown);

  String toJson() {
    if (this == unknown) throw StateError('cannot send NotificationMode.unknown');
    return value;
  }
}

/// Visible push notifications. Data pushes (app state sync) are always sent.
@immutable
class NotificationPrefs {
  const NotificationPrefs({this.mode = NotificationMode.milestones, this.hideTitles = false});

  factory NotificationPrefs.fromJson(Map<String, dynamic> json) => NotificationPrefs(
    mode: json['mode'] == null
        ? NotificationMode.milestones
        : NotificationMode.fromJson(json['mode'] as String),
    hideTitles: json['hide_titles'] == null ? false : json['hide_titles'] as bool,
  );

  /// milestones: when chapter 1 and the whole book are ready; every_chapter: every finished chapter; off: no visible notification
  final NotificationMode mode;

  /// Replace book and chapter titles with generic text in notifications
  final bool hideTitles;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'mode': mode.toJson(),
    'hide_titles': hideTitles,
  };

  @override
  String toString() => 'NotificationPrefs(…)';
}

enum ProcessingAction {
  pause('pause'),
  resume('resume'),
  cancel('cancel'),
  retry('retry'),
  prioritize('prioritize'),

  /// A value this app version does not know (the backend is newer).
  unknown('');

  const ProcessingAction(this.value);

  final String value;

  static ProcessingAction fromJson(String json) =>
      values.firstWhere((e) => e != unknown && e.value == json, orElse: () => unknown);

  String toJson() {
    if (this == unknown) throw StateError('cannot send ProcessingAction.unknown');
    return value;
  }
}

@immutable
class ProcessingActionResult {
  const ProcessingActionResult({
    required this.action,
    required this.bookStatus,
    required this.bookDeleted,
    required this.rendersChanged,
    required this.jobsChanged,
  });

  factory ProcessingActionResult.fromJson(Map<String, dynamic> json) => ProcessingActionResult(
    action: ProcessingAction.fromJson(json['action'] as String),
    bookStatus: json['book_status'] == null
        ? null
        : BookStatus.fromJson(json['book_status'] as String),
    bookDeleted: json['book_deleted'] as bool,
    rendersChanged: (json['renders_changed'] as num).toInt(),
    jobsChanged: (json['jobs_changed'] as num).toInt(),
  );

  final ProcessingAction action;

  /// null when the book was deleted
  final BookStatus? bookStatus;

  final bool bookDeleted;

  final int rendersChanged;

  final int jobsChanged;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'action': action.toJson(),
    'book_status': bookStatus == null ? null : bookStatus!.toJson(),
    'book_deleted': bookDeleted,
    'renders_changed': rendersChanged,
    'jobs_changed': jobsChanged,
  };

  @override
  String toString() => 'ProcessingActionResult(…)';
}

@immutable
class ProcessingBook {
  const ProcessingBook({
    required this.bookId,
    required this.title,
    required this.authors,
    required this.status,
    required this.renderId,
    required this.stage,
    required this.progress,
    required this.chaptersReady,
    required this.chaptersTotal,
    required this.canListenNow,
    required this.queuePosition,
    required this.etaFirstListen,
    required this.etaDone,
    required this.etaRemainingS,
    required this.etaRange,
    required this.etaRough,
    required this.paused,
    required this.cancelled,
    required this.waitingForGpu,
    required this.failedReason,
    required this.failedChapters,
    this.renderError,
    required this.hasFailedSegments,
    required this.createdAt,
    this.explicitNulls = const {},
  });

  factory ProcessingBook.fromJson(Map<String, dynamic> json) => ProcessingBook(
    bookId: json['book_id'] as String,
    title: json['title'] as String,
    authors: (json['authors'] as List<dynamic>).map((e) => e as String).toList(),
    status: BookStatus.fromJson(json['status'] as String),
    renderId: json['render_id'] == null ? null : json['render_id'] as String,
    stage: (json['stage'] as num).toInt(),
    progress: (json['progress'] as num).toDouble(),
    chaptersReady: (json['chapters_ready'] as num).toInt(),
    chaptersTotal: (json['chapters_total'] as num).toInt(),
    canListenNow: json['can_listen_now'] as bool,
    queuePosition: json['queue_position'] == null ? null : (json['queue_position'] as num).toInt(),
    etaFirstListen: json['eta_first_listen'] == null
        ? null
        : DateTime.parse(json['eta_first_listen'] as String),
    etaDone: json['eta_done'] == null ? null : DateTime.parse(json['eta_done'] as String),
    etaRemainingS: json['eta_remaining_s'] == null
        ? null
        : (json['eta_remaining_s'] as num).toInt(),
    etaRange: json['eta_range'] == null
        ? null
        : EtaRangeOut.fromJson(json['eta_range'] as Map<String, dynamic>),
    etaRough: json['eta_rough'] as bool,
    paused: json['paused'] as bool,
    cancelled: json['cancelled'] as bool,
    waitingForGpu: json['waiting_for_gpu'] as bool,
    failedReason: json['failed_reason'] == null ? null : json['failed_reason'] as String,
    failedChapters: (json['failed_chapters'] as num).toInt(),
    renderError: json['render_error'] == null ? null : json['render_error'] as String,
    hasFailedSegments: json['has_failed_segments'] as bool,
    createdAt: DateTime.parse(json['created_at'] as String),
  );

  final String bookId;

  final String title;

  final List<String> authors;

  final BookStatus status;

  /// Default render, once the book is confirmed
  final String? renderId;

  /// 1 upload, 2 metadata/parsing, 3 confirm (waiting for the user), 4 read chapters, 5 render, 6 assemble, 7 done
  final int stage;

  /// Rendered characters / total characters
  final double progress;

  final int chaptersReady;

  final int chaptersTotal;

  /// Chapter 1 is playable
  final bool canListenNow;

  /// 1-based; null when not queued
  final int? queuePosition;

  /// Chapter 1 playable; null if now/n.a.
  final DateTime? etaFirstListen;

  final DateTime? etaDone;

  /// eta_done - now, rounded (5 / 10 min)
  final int? etaRemainingS;

  final EtaRangeOut? etaRange;

  /// Fewer than 3 measured chapters: 'rough estimate'
  final bool etaRough;

  final bool paused;

  final bool cancelled;

  /// Show 'waiting for a render machine', not an ETA
  final bool waitingForGpu;

  final String? failedReason;

  final int failedChapters;

  /// Why chapters failed to render: quota_exceeded (TTS credits used up), auth_failed (TTS API key missing/invalid), engine_unavailable, voice_unavailable, ... Retry the failed chapters once fixed.
  final String? renderError;

  /// Some segments were replaced by silence
  final bool hasFailedSegments;

  final DateTime createdAt;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'book_id': bookId,
    'title': title,
    'authors': authors,
    'status': status.toJson(),
    'render_id': renderId,
    'stage': stage,
    'progress': progress,
    'chapters_ready': chaptersReady,
    'chapters_total': chaptersTotal,
    'can_listen_now': canListenNow,
    'queue_position': queuePosition,
    'eta_first_listen': etaFirstListen == null ? null : etaFirstListen!.toUtc().toIso8601String(),
    'eta_done': etaDone == null ? null : etaDone!.toUtc().toIso8601String(),
    'eta_remaining_s': etaRemainingS,
    'eta_range': etaRange == null ? null : etaRange!.toJson(),
    'eta_rough': etaRough,
    'paused': paused,
    'cancelled': cancelled,
    'waiting_for_gpu': waitingForGpu,
    'failed_reason': failedReason,
    'failed_chapters': failedChapters,
    if (renderError != null)
      'render_error': renderError!
    else if (explicitNulls.contains('render_error'))
      'render_error': null,
    'has_failed_segments': hasFailedSegments,
    'created_at': createdAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'ProcessingBook(…)';
}

@immutable
class ProcessingChapter {
  const ProcessingChapter({
    required this.chapterId,
    required this.idx,
    required this.title,
    required this.status,
    required this.doneChars,
    required this.totalChars,
    required this.durationMs,
    required this.eta,
  });

  factory ProcessingChapter.fromJson(Map<String, dynamic> json) => ProcessingChapter(
    chapterId: json['chapter_id'] as String,
    idx: (json['idx'] as num).toInt(),
    title: json['title'] as String,
    status: json['status'] == null ? null : ChapterAudioStatus.fromJson(json['status'] as String),
    doneChars: (json['done_chars'] as num).toInt(),
    totalChars: (json['total_chars'] as num).toInt(),
    durationMs: json['duration_ms'] == null ? null : (json['duration_ms'] as num).toInt(),
    eta: json['eta'] == null ? null : DateTime.parse(json['eta'] as String),
  );

  final String chapterId;

  final int idx;

  final String title;

  /// null: no render yet
  final ChapterAudioStatus? status;

  final int doneChars;

  final int totalChars;

  final int? durationMs;

  /// When this chapter becomes playable
  final DateTime? eta;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'chapter_id': chapterId,
    'idx': idx,
    'title': title,
    'status': status == null ? null : status!.toJson(),
    'done_chars': doneChars,
    'total_chars': totalChars,
    'duration_ms': durationMs,
    'eta': eta == null ? null : eta!.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'ProcessingChapter(…)';
}

@immutable
class ProcessingDetail {
  const ProcessingDetail({
    required this.bookId,
    required this.title,
    required this.authors,
    required this.status,
    required this.renderId,
    required this.stage,
    required this.progress,
    required this.chaptersReady,
    required this.chaptersTotal,
    required this.canListenNow,
    required this.queuePosition,
    required this.etaFirstListen,
    required this.etaDone,
    required this.etaRemainingS,
    required this.etaRange,
    required this.etaRough,
    required this.paused,
    required this.cancelled,
    required this.waitingForGpu,
    required this.failedReason,
    required this.failedChapters,
    this.renderError,
    required this.hasFailedSegments,
    required this.createdAt,
    required this.chapters,
    required this.generatedAt,
    this.explicitNulls = const {},
  });

  factory ProcessingDetail.fromJson(Map<String, dynamic> json) => ProcessingDetail(
    bookId: json['book_id'] as String,
    title: json['title'] as String,
    authors: (json['authors'] as List<dynamic>).map((e) => e as String).toList(),
    status: BookStatus.fromJson(json['status'] as String),
    renderId: json['render_id'] == null ? null : json['render_id'] as String,
    stage: (json['stage'] as num).toInt(),
    progress: (json['progress'] as num).toDouble(),
    chaptersReady: (json['chapters_ready'] as num).toInt(),
    chaptersTotal: (json['chapters_total'] as num).toInt(),
    canListenNow: json['can_listen_now'] as bool,
    queuePosition: json['queue_position'] == null ? null : (json['queue_position'] as num).toInt(),
    etaFirstListen: json['eta_first_listen'] == null
        ? null
        : DateTime.parse(json['eta_first_listen'] as String),
    etaDone: json['eta_done'] == null ? null : DateTime.parse(json['eta_done'] as String),
    etaRemainingS: json['eta_remaining_s'] == null
        ? null
        : (json['eta_remaining_s'] as num).toInt(),
    etaRange: json['eta_range'] == null
        ? null
        : EtaRangeOut.fromJson(json['eta_range'] as Map<String, dynamic>),
    etaRough: json['eta_rough'] as bool,
    paused: json['paused'] as bool,
    cancelled: json['cancelled'] as bool,
    waitingForGpu: json['waiting_for_gpu'] as bool,
    failedReason: json['failed_reason'] == null ? null : json['failed_reason'] as String,
    failedChapters: (json['failed_chapters'] as num).toInt(),
    renderError: json['render_error'] == null ? null : json['render_error'] as String,
    hasFailedSegments: json['has_failed_segments'] as bool,
    createdAt: DateTime.parse(json['created_at'] as String),
    chapters: (json['chapters'] as List<dynamic>)
        .map((e) => ProcessingChapter.fromJson(e as Map<String, dynamic>))
        .toList(),
    generatedAt: DateTime.parse(json['generated_at'] as String),
  );

  final String bookId;

  final String title;

  final List<String> authors;

  final BookStatus status;

  /// Default render, once the book is confirmed
  final String? renderId;

  /// 1 upload, 2 metadata/parsing, 3 confirm (waiting for the user), 4 read chapters, 5 render, 6 assemble, 7 done
  final int stage;

  /// Rendered characters / total characters
  final double progress;

  final int chaptersReady;

  final int chaptersTotal;

  /// Chapter 1 is playable
  final bool canListenNow;

  /// 1-based; null when not queued
  final int? queuePosition;

  /// Chapter 1 playable; null if now/n.a.
  final DateTime? etaFirstListen;

  final DateTime? etaDone;

  /// eta_done - now, rounded (5 / 10 min)
  final int? etaRemainingS;

  final EtaRangeOut? etaRange;

  /// Fewer than 3 measured chapters: 'rough estimate'
  final bool etaRough;

  final bool paused;

  final bool cancelled;

  /// Show 'waiting for a render machine', not an ETA
  final bool waitingForGpu;

  final String? failedReason;

  final int failedChapters;

  /// Why chapters failed to render: quota_exceeded (TTS credits used up), auth_failed (TTS API key missing/invalid), engine_unavailable, voice_unavailable, ... Retry the failed chapters once fixed.
  final String? renderError;

  /// Some segments were replaced by silence
  final bool hasFailedSegments;

  final DateTime createdAt;

  final List<ProcessingChapter> chapters;

  final DateTime generatedAt;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'book_id': bookId,
    'title': title,
    'authors': authors,
    'status': status.toJson(),
    'render_id': renderId,
    'stage': stage,
    'progress': progress,
    'chapters_ready': chaptersReady,
    'chapters_total': chaptersTotal,
    'can_listen_now': canListenNow,
    'queue_position': queuePosition,
    'eta_first_listen': etaFirstListen == null ? null : etaFirstListen!.toUtc().toIso8601String(),
    'eta_done': etaDone == null ? null : etaDone!.toUtc().toIso8601String(),
    'eta_remaining_s': etaRemainingS,
    'eta_range': etaRange == null ? null : etaRange!.toJson(),
    'eta_rough': etaRough,
    'paused': paused,
    'cancelled': cancelled,
    'waiting_for_gpu': waitingForGpu,
    'failed_reason': failedReason,
    'failed_chapters': failedChapters,
    if (renderError != null)
      'render_error': renderError!
    else if (explicitNulls.contains('render_error'))
      'render_error': null,
    'has_failed_segments': hasFailedSegments,
    'created_at': createdAt.toUtc().toIso8601String(),
    'chapters': chapters.map((e) => e.toJson()).toList(),
    'generated_at': generatedAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'ProcessingDetail(…)';
}

@immutable
class ProcessingList {
  const ProcessingList({
    required this.books,
    required this.waitingForGpu,
    required this.waitingSince,
    required this.generatedAt,
  });

  factory ProcessingList.fromJson(Map<String, dynamic> json) => ProcessingList(
    books: (json['books'] as List<dynamic>)
        .map((e) => ProcessingBook.fromJson(e as Map<String, dynamic>))
        .toList(),
    waitingForGpu: json['waiting_for_gpu'] as bool,
    waitingSince: json['waiting_since'] == null
        ? null
        : DateTime.parse(json['waiting_since'] as String),
    generatedAt: DateTime.parse(json['generated_at'] as String),
  );

  /// Unfinished books in processing order
  final List<ProcessingBook> books;

  final bool waitingForGpu;

  final DateTime? waitingSince;

  final DateTime generatedAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'books': books.map((e) => e.toJson()).toList(),
    'waiting_for_gpu': waitingForGpu,
    'waiting_since': waitingSince == null ? null : waitingSince!.toUtc().toIso8601String(),
    'generated_at': generatedAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'ProcessingList(…)';
}

@immutable
class ProgressIn {
  const ProgressIn({
    required this.renderId,
    required this.chapterId,
    required this.positionMs,
    this.speed = 1.0,
    this.finished = false,
    required this.updatedAt,
  });

  factory ProgressIn.fromJson(Map<String, dynamic> json) => ProgressIn(
    renderId: json['render_id'] as String,
    chapterId: json['chapter_id'] as String,
    positionMs: (json['position_ms'] as num).toInt(),
    speed: json['speed'] == null ? 1.0 : (json['speed'] as num).toDouble(),
    finished: json['finished'] == null ? false : json['finished'] as bool,
    updatedAt: DateTime.parse(json['updated_at'] as String),
  );

  final String renderId;

  final String chapterId;

  /// Position in the chapter's original audio time
  final int positionMs;

  final double speed;

  final bool finished;

  /// When the position was recorded on the device; the newer one wins. Values in the future are clamped to the server's clock.
  final DateTime updatedAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'render_id': renderId,
    'chapter_id': chapterId,
    'position_ms': positionMs,
    'speed': speed,
    'finished': finished,
    'updated_at': updatedAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'ProgressIn(…)';
}

@immutable
class ProgressOut {
  const ProgressOut({
    required this.renderId,
    required this.chapterId,
    required this.positionMs,
    required this.speed,
    required this.finished,
    required this.updatedAt,
  });

  factory ProgressOut.fromJson(Map<String, dynamic> json) => ProgressOut(
    renderId: json['render_id'] as String,
    chapterId: json['chapter_id'] as String,
    positionMs: (json['position_ms'] as num).toInt(),
    speed: (json['speed'] as num).toDouble(),
    finished: json['finished'] as bool,
    updatedAt: DateTime.parse(json['updated_at'] as String),
  );

  final String renderId;

  final String chapterId;

  final int positionMs;

  final double speed;

  final bool finished;

  final DateTime updatedAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'render_id': renderId,
    'chapter_id': chapterId,
    'position_ms': positionMs,
    'speed': speed,
    'finished': finished,
    'updated_at': updatedAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'ProgressOut(…)';
}

@immutable
class ProgressPutResponse {
  const ProgressPutResponse({required this.applied, required this.progress});

  factory ProgressPutResponse.fromJson(Map<String, dynamic> json) => ProgressPutResponse(
    applied: json['applied'] as bool,
    progress: ProgressOut.fromJson(json['progress'] as Map<String, dynamic>),
  );

  /// False when the server already had a newer position
  final bool applied;

  /// The server's current position (the winner)
  final ProgressOut progress;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'applied': applied,
    'progress': progress.toJson(),
  };

  @override
  String toString() => 'ProgressPutResponse(…)';
}

@immutable
class PushTokenRequest {
  const PushTokenRequest({required this.pushToken});

  factory PushTokenRequest.fromJson(Map<String, dynamic> json) =>
      PushTokenRequest(pushToken: json['push_token'] == null ? null : json['push_token'] as String);

  /// FCM registration token; null stops pushes to this device
  final String? pushToken;

  Map<String, dynamic> toJson() => <String, dynamic>{'push_token': pushToken};

  @override
  String toString() => 'PushTokenRequest(…)';
}

@immutable
class RefreshRequest {
  const RefreshRequest({required this.refreshToken});

  factory RefreshRequest.fromJson(Map<String, dynamic> json) =>
      RefreshRequest(refreshToken: json['refresh_token'] as String);

  final String refreshToken;

  Map<String, dynamic> toJson() => <String, dynamic>{'refresh_token': refreshToken};

  @override
  String toString() => 'RefreshRequest(…)';
}

@immutable
class RenderChapter {
  const RenderChapter({
    required this.chapterId,
    required this.idx,
    required this.title,
    required this.status,
    required this.doneChars,
    required this.totalChars,
    required this.durationMs,
    required this.chapterKey,
  });

  factory RenderChapter.fromJson(Map<String, dynamic> json) => RenderChapter(
    chapterId: json['chapter_id'] as String,
    idx: (json['idx'] as num).toInt(),
    title: json['title'] as String,
    status: ChapterAudioStatus.fromJson(json['status'] as String),
    doneChars: (json['done_chars'] as num).toInt(),
    totalChars: json['total_chars'] == null ? null : (json['total_chars'] as num).toInt(),
    durationMs: json['duration_ms'] == null ? null : (json['duration_ms'] as num).toInt(),
    chapterKey: json['chapter_key'] == null ? null : json['chapter_key'] as String,
  );

  final String chapterId;

  final int idx;

  final String title;

  final ChapterAudioStatus status;

  final int doneChars;

  final int? totalChars;

  final int? durationMs;

  final String? chapterKey;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'chapter_id': chapterId,
    'idx': idx,
    'title': title,
    'status': status.toJson(),
    'done_chars': doneChars,
    'total_chars': totalChars,
    'duration_ms': durationMs,
    'chapter_key': chapterKey,
  };

  @override
  String toString() => 'RenderChapter(…)';
}

@immutable
class RenderCreate {
  const RenderCreate({required this.voiceId, this.makeDefault = false});

  factory RenderCreate.fromJson(Map<String, dynamic> json) => RenderCreate(
    voiceId: json['voice_id'] as String,
    makeDefault: json['make_default'] == null ? false : json['make_default'] as bool,
  );

  final String voiceId;

  final bool makeDefault;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'voice_id': voiceId,
    'make_default': makeDefault,
  };

  @override
  String toString() => 'RenderCreate(…)';
}

@immutable
class RenderCreated {
  const RenderCreated({required this.renderId});

  factory RenderCreated.fromJson(Map<String, dynamic> json) =>
      RenderCreated(renderId: json['render_id'] as String);

  final String renderId;

  Map<String, dynamic> toJson() => <String, dynamic>{'render_id': renderId};

  @override
  String toString() => 'RenderCreated(…)';
}

@immutable
class RenderOut {
  const RenderOut({
    required this.id,
    required this.bookId,
    required this.voiceId,
    required this.voiceName,
    required this.engine,
    required this.engineVersion,
    required this.isDefault,
    required this.paused,
    required this.cancelled,
    required this.createdAt,
    required this.chapters,
  });

  factory RenderOut.fromJson(Map<String, dynamic> json) => RenderOut(
    id: json['id'] as String,
    bookId: json['book_id'] as String,
    voiceId: json['voice_id'] as String,
    voiceName: json['voice_name'] as String,
    engine: json['engine'] as String,
    engineVersion: json['engine_version'] as String,
    isDefault: json['is_default'] as bool,
    paused: json['paused'] as bool,
    cancelled: json['cancelled'] as bool,
    createdAt: DateTime.parse(json['created_at'] as String),
    chapters: (json['chapters'] as List<dynamic>)
        .map((e) => RenderChapter.fromJson(e as Map<String, dynamic>))
        .toList(),
  );

  final String id;

  final String bookId;

  final String voiceId;

  final String voiceName;

  final String engine;

  final String engineVersion;

  final bool isDefault;

  final bool paused;

  final bool cancelled;

  final DateTime createdAt;

  final List<RenderChapter> chapters;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'book_id': bookId,
    'voice_id': voiceId,
    'voice_name': voiceName,
    'engine': engine,
    'engine_version': engineVersion,
    'is_default': isDefault,
    'paused': paused,
    'cancelled': cancelled,
    'created_at': createdAt.toUtc().toIso8601String(),
    'chapters': chapters.map((e) => e.toJson()).toList(),
  };

  @override
  String toString() => 'RenderOut(…)';
}

@immutable
class RenderSummary {
  const RenderSummary({required this.id, required this.chaptersTotal, required this.chaptersDone});

  factory RenderSummary.fromJson(Map<String, dynamic> json) => RenderSummary(
    id: json['id'] as String,
    chaptersTotal: (json['chapters_total'] as num).toInt(),
    chaptersDone: (json['chapters_done'] as num).toInt(),
  );

  final String id;

  final int chaptersTotal;

  final int chaptersDone;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'chapters_total': chaptersTotal,
    'chapters_done': chaptersDone,
  };

  @override
  String toString() => 'RenderSummary(…)';
}

@immutable
class RenderUpdate {
  const RenderUpdate({required this.isDefault});

  factory RenderUpdate.fromJson(Map<String, dynamic> json) =>
      RenderUpdate(isDefault: json['is_default'] as bool);

  final bool isDefault;

  Map<String, dynamic> toJson() => <String, dynamic>{'is_default': isDefault};

  @override
  String toString() => 'RenderUpdate(…)';
}

@immutable
class ResegmentOut {
  const ResegmentOut({required this.chaptersChanged, required this.chaptersStale});

  factory ResegmentOut.fromJson(Map<String, dynamic> json) => ResegmentOut(
    chaptersChanged: (json['chapters_changed'] as num).toInt(),
    chaptersStale: (json['chapters_stale'] as num).toInt(),
  );

  final int chaptersChanged;

  final int chaptersStale;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'chapters_changed': chaptersChanged,
    'chapters_stale': chaptersStale,
  };

  @override
  String toString() => 'ResegmentOut(…)';
}

enum SegmentKind {
  intro('intro'),
  heading('heading'),
  body('body'),

  /// A value this app version does not know (the backend is newer).
  unknown('');

  const SegmentKind(this.value);

  final String value;

  static SegmentKind fromJson(String json) =>
      values.firstWhere((e) => e != unknown && e.value == json, orElse: () => unknown);

  String toJson() {
    if (this == unknown) throw StateError('cannot send SegmentKind.unknown');
    return value;
  }
}

@immutable
class SegmentTextOut {
  const SegmentTextOut({
    required this.idx,
    required this.para,
    required this.kind,
    required this.text,
  });

  factory SegmentTextOut.fromJson(Map<String, dynamic> json) => SegmentTextOut(
    idx: (json['idx'] as num).toInt(),
    para: (json['para'] as num).toInt(),
    kind: SegmentKind.fromJson(json['kind'] as String),
    text: json['text'] as String,
  );

  /// Segment index, matches the sentence index in timings.json
  final int idx;

  /// Paragraph index; -1 for the spoken intro
  final int para;

  final SegmentKind kind;

  final String text;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'idx': idx,
    'para': para,
    'kind': kind.toJson(),
    'text': text,
  };

  @override
  String toString() => 'SegmentTextOut(…)';
}

@immutable
class TokenPairResponse {
  const TokenPairResponse({
    required this.deviceId,
    required this.accessToken,
    this.tokenType = 'bearer',
    required this.expiresIn,
    required this.refreshToken,
    required this.refreshExpiresAt,
  });

  factory TokenPairResponse.fromJson(Map<String, dynamic> json) => TokenPairResponse(
    deviceId: json['device_id'] as String,
    accessToken: json['access_token'] as String,
    tokenType: json['token_type'] == null ? 'bearer' : json['token_type'] as String,
    expiresIn: (json['expires_in'] as num).toInt(),
    refreshToken: json['refresh_token'] as String,
    refreshExpiresAt: DateTime.parse(json['refresh_expires_at'] as String),
  );

  final String deviceId;

  final String accessToken;

  final String tokenType;

  /// Access token lifetime in seconds
  final int expiresIn;

  final String refreshToken;

  final DateTime refreshExpiresAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'device_id': deviceId,
    'access_token': accessToken,
    'token_type': tokenType,
    'expires_in': expiresIn,
    'refresh_token': refreshToken,
    'refresh_expires_at': refreshExpiresAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'TokenPairResponse(…)';
}

@immutable
class UploadTarget {
  const UploadTarget({
    required this.url,
    this.method = 'PUT',
    required this.headers,
    required this.expiresAt,
  });

  factory UploadTarget.fromJson(Map<String, dynamic> json) => UploadTarget(
    url: json['url'] as String,
    method: json['method'] == null ? 'PUT' : json['method'] as String,
    headers: (json['headers'] as Map<String, dynamic>).map((k, e) => MapEntry(k, e as String)),
    expiresAt: DateTime.parse(json['expires_at'] as String),
  );

  final String url;

  final String method;

  /// Send exactly these headers with the PUT
  final Map<String, String> headers;

  final DateTime expiresAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'url': url,
    'method': method,
    'headers': headers,
    'expires_at': expiresAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'UploadTarget(…)';
}

/// MVP: ``kind=preset`` only; cloned voices (reference audio + consent) come in Phase 3.
@immutable
class VoiceCreate {
  const VoiceCreate({
    this.kind = 'preset',
    required this.name,
    required this.engine,
    this.params,
    this.explicitNulls = const {},
  });

  factory VoiceCreate.fromJson(Map<String, dynamic> json) => VoiceCreate(
    kind: json['kind'] == null ? 'preset' : json['kind'] as String,
    name: json['name'] as String,
    engine: json['engine'] as String,
    params: json['params'] == null ? null : Map<String, Object?>.from(json['params'] as Map),
  );

  final String kind;

  final String name;

  final String engine;

  final Map<String, Object?>? params;

  /// JSON names of optional fields to send as an explicit `null` (PATCH: clear
  /// the field). Other optional fields that are null are left out of [toJson].
  final Set<String> explicitNulls;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'kind': kind,
    'name': name,
    'engine': engine,
    if (params != null) 'params': params! else if (explicitNulls.contains('params')) 'params': null,
  };

  @override
  String toString() => 'VoiceCreate(…)';
}

enum VoiceKind {
  preset('preset'),
  cloned('cloned'),

  /// A value this app version does not know (the backend is newer).
  unknown('');

  const VoiceKind(this.value);

  final String value;

  static VoiceKind fromJson(String json) =>
      values.firstWhere((e) => e != unknown && e.value == json, orElse: () => unknown);

  String toJson() {
    if (this == unknown) throw StateError('cannot send VoiceKind.unknown');
    return value;
  }
}

@immutable
class VoiceOut {
  const VoiceOut({
    required this.id,
    required this.name,
    required this.kind,
    required this.engine,
    required this.params,
    required this.consentConfirmed,
  });

  factory VoiceOut.fromJson(Map<String, dynamic> json) => VoiceOut(
    id: json['id'] as String,
    name: json['name'] as String,
    kind: VoiceKind.fromJson(json['kind'] as String),
    engine: json['engine'] as String,
    params: Map<String, Object?>.from(json['params'] as Map),
    consentConfirmed: json['consent_confirmed'] as bool,
  );

  final String id;

  final String name;

  final VoiceKind kind;

  final String engine;

  final Map<String, Object?> params;

  final bool consentConfirmed;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'id': id,
    'name': name,
    'kind': kind.toJson(),
    'engine': engine,
    'params': params,
    'consent_confirmed': consentConfirmed,
  };

  @override
  String toString() => 'VoiceOut(…)';
}

@immutable
class VoicePreviewRequested {
  const VoicePreviewRequested({required this.queued});

  factory VoicePreviewRequested.fromJson(Map<String, dynamic> json) =>
      VoicePreviewRequested(queued: json['queued'] as bool);

  /// false when a preview job was already queued or running
  final bool queued;

  Map<String, dynamic> toJson() => <String, dynamic>{'queued': queued};

  @override
  String toString() => 'VoicePreviewRequested(…)';
}

@immutable
class VoicePreviewUrl {
  const VoicePreviewUrl({required this.url, required this.expiresAt});

  factory VoicePreviewUrl.fromJson(Map<String, dynamic> json) => VoicePreviewUrl(
    url: json['url'] as String,
    expiresAt: DateTime.parse(json['expires_at'] as String),
  );

  final String url;

  final DateTime expiresAt;

  Map<String, dynamic> toJson() => <String, dynamic>{
    'url': url,
    'expires_at': expiresAt.toUtc().toIso8601String(),
  };

  @override
  String toString() => 'VoicePreviewUrl(…)';
}

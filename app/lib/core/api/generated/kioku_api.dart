// dart format width=100
// GENERATED CODE - DO NOT MODIFY BY HAND.
// Source: openapi/kioku.openapi.json. Regenerate with `make app-client`
// (tool/gen_client.py).
//
// ignore_for_file: type=lint

import 'package:dio/dio.dart';

import 'models.dart';

/// `RequestOptions.extra` key set on endpoints that take no access token
/// (login, refresh). The auth interceptor skips them.
const kPublicEndpoint = 'kioku.public';

/// Endpoints tagged `auth`.
class AuthApi {
  const AuthApi(this._dio);

  final Dio _dio;

  /// Login
  ///
  /// Log in and register this device (or reuse it, when ``install_id`` matches one of the
  /// user's active devices). 401 on wrong username, password or TOTP code (one
  /// generic error); 429 when rate limited (``Retry-After`` header).
  ///
  /// `POST /api/v1/auth/login` (`auth_login`).
  Future<TokenPairResponse> login({required LoginRequest body, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/auth/login',
      data: body.toJson(),
      options: Options(method: 'POST', extra: const {kPublicEndpoint: true}),
      cancelToken: cancelToken,
    );
    return TokenPairResponse.fromJson(response.data as Map<String, dynamic>);
  }

  /// Logout
  ///
  /// Revoke the current device (its refresh token stops working).
  ///
  /// `POST /api/v1/auth/logout` (`auth_logout`).
  Future<void> logout({CancelToken? cancelToken}) async {
    await _dio.request<void>(
      '/api/v1/auth/logout',
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
  }

  /// Refresh
  ///
  /// Exchange the refresh token for a new pair. The old refresh token stops working; using
  /// it again revokes the device (the user must log in again).
  ///
  /// `POST /api/v1/auth/refresh` (`auth_refresh`).
  Future<TokenPairResponse> refresh({
    required RefreshRequest body,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/auth/refresh',
      data: body.toJson(),
      options: Options(method: 'POST', extra: const {kPublicEndpoint: true}),
      cancelToken: cancelToken,
    );
    return TokenPairResponse.fromJson(response.data as Map<String, dynamic>);
  }
}

/// Endpoints tagged `bookmarks`.
class BookmarksApi {
  const BookmarksApi(this._dio);

  final Dio _dio;

  /// Create Bookmark
  ///
  /// Create a bookmark. Idempotent: re-sending an existing ``id`` returns the stored one.
  ///
  /// `POST /api/v1/bookmarks` (`bookmarks_create`).
  Future<BookmarkOut> create({required BookmarkIn body, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/bookmarks',
      data: body.toJson(),
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return BookmarkOut.fromJson(response.data as Map<String, dynamic>);
  }

  /// Delete Bookmark
  ///
  /// `DELETE /api/v1/bookmarks/{bookmark_id}` (`bookmarks_delete`).
  Future<void> delete({required String bookmarkId, CancelToken? cancelToken}) async {
    await _dio.request<void>(
      '/api/v1/bookmarks/${Uri.encodeComponent(bookmarkId)}',
      options: Options(method: 'DELETE'),
      cancelToken: cancelToken,
    );
  }

  /// List Bookmarks
  ///
  /// Bookmarks of one book (or all books), ordered by chapter then position.
  ///
  /// `GET /api/v1/bookmarks` (`bookmarks_list`).
  Future<List<BookmarkOut>> list({String? bookId, CancelToken? cancelToken}) async {
    final query = <String, dynamic>{if (bookId != null) 'book_id': bookId};
    final response = await _dio.request<Object?>(
      '/api/v1/bookmarks',
      queryParameters: query,
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return (response.data as List<dynamic>)
        .map((e) => BookmarkOut.fromJson(e as Map<String, dynamic>))
        .toList();
  }
}

/// Endpoints tagged `books`.
class BooksApi {
  const BooksApi(this._dio);

  final Dio _dio;

  /// Confirm Book
  ///
  /// Confirm the metadata and start rendering with ``voice_id`` (``review -> ready``).
  ///
  /// `POST /api/v1/books/{book_id}/confirm` (`books_confirm`).
  Future<ConfirmResponse> confirm({
    required ConfirmRequest body,
    required String bookId,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}/confirm',
      data: body.toJson(),
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return ConfirmResponse.fromJson(response.data as Map<String, dynamic>);
  }

  /// Delete Book
  ///
  /// Delete the book and all its audio (files are removed in the background).
  ///
  /// `DELETE /api/v1/books/{book_id}` (`books_delete`).
  Future<void> delete({required String bookId, CancelToken? cancelToken}) async {
    await _dio.request<void>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}',
      options: Options(method: 'DELETE'),
      cancelToken: cancelToken,
    );
  }

  /// Get Book
  ///
  /// Metadata, chapters (with the default render's audio status) and renders.
  ///
  /// `GET /api/v1/books/{book_id}` (`books_get`).
  Future<BookDetail> get_({required String bookId, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return BookDetail.fromJson(response.data as Map<String, dynamic>);
  }

  /// Init Book
  ///
  /// Start an upload. 201 with a presigned PUT for a new book (status ``uploading``); 200
  /// with the existing book for a known sha256 (``upload`` is null, or a fresh URL if that
  /// book is still ``uploading``). EPUB, PDF (with a text layer) and TXT are accepted, by file
  /// extension, else ``content_type``. 413 above the size limit, 415 for other formats.
  ///
  /// `POST /api/v1/books/init` (`books_init`).
  Future<BookInitResponse> init({required BookInitRequest body, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/books/init',
      data: body.toJson(),
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return BookInitResponse.fromJson(response.data as Map<String, dynamic>);
  }

  /// Isbn Suggestions
  ///
  /// Metadata suggestions from Open Library for an ISBN (suggest-only: nothing is saved).
  /// 422 ``isbn_missing`` (no ISBN given and none in the book) or ``invalid_isbn`` (bad
  /// checksum); 503 ``isbn_lookup_disabled`` / ``isbn_lookup_unavailable``.
  ///
  /// `GET /api/v1/books/{book_id}/isbn-suggestions` (`books_isbn_suggestions`).
  Future<IsbnSuggestionsOut> isbnSuggestions({
    required String bookId,
    String? isbn,
    CancelToken? cancelToken,
  }) async {
    final query = <String, dynamic>{if (isbn != null) 'isbn': isbn};
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}/isbn-suggestions',
      queryParameters: query,
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return IsbnSuggestionsOut.fromJson(response.data as Map<String, dynamic>);
  }

  /// List Books
  ///
  /// The library: most recently listened first, then most recently added.
  ///
  /// `GET /api/v1/books` (`books_list`).
  Future<List<LibraryBook>> list({
    String? q,
    BookStatus? status,
    String? author,
    String? series,
    String? tag,
    CancelToken? cancelToken,
  }) async {
    final query = <String, dynamic>{
      if (q != null) 'q': q,
      if (status != null) 'status': status.toJson(),
      if (author != null) 'author': author,
      if (series != null) 'series': series,
      if (tag != null) 'tag': tag,
    };
    final response = await _dio.request<Object?>(
      '/api/v1/books',
      queryParameters: query,
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return (response.data as List<dynamic>)
        .map((e) => LibraryBook.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  /// Preview Book
  ///
  /// The beginning of every chapter's text, to check the extraction (PDF and TXT especially)
  /// before confirming. The full text of one chapter is at ``GET /chapters/{id}/text``.
  ///
  /// `GET /api/v1/books/{book_id}/preview` (`books_preview`).
  Future<BookPreviewOut> preview({
    required String bookId,
    int? chars,
    CancelToken? cancelToken,
  }) async {
    final query = <String, dynamic>{if (chars != null) 'chars': chars};
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}/preview',
      queryParameters: query,
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return BookPreviewOut.fromJson(response.data as Map<String, dynamic>);
  }

  /// Set Cover
  ///
  /// Replace the cover (re-encoded as JPEG, longest side at most 1200 px).
  ///
  /// `PUT /api/v1/books/{book_id}/cover` (`books_set_cover`).
  Future<BookOut> setCover({
    required MultipartFile file,
    required String bookId,
    CancelToken? cancelToken,
  }) async {
    final form = FormData()..files.addAll([MapEntry('file', file)]);
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}/cover',
      data: form,
      options: Options(method: 'PUT'),
      cancelToken: cancelToken,
    );
    return BookOut.fromJson(response.data as Map<String, dynamic>);
  }

  /// Update Book
  ///
  /// Edit metadata. Changing the language, title/spoken title or authors recomputes the
  /// segments; rendered chapters whose text changed become ``stale`` and are re-rendered.
  ///
  /// `PATCH /api/v1/books/{book_id}` (`books_update`).
  Future<BookUpdateResponse> update({
    required BookUpdate body,
    required String bookId,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}',
      data: body.toJson(),
      options: Options(method: 'PATCH'),
      cancelToken: cancelToken,
    );
    return BookUpdateResponse.fromJson(response.data as Map<String, dynamic>);
  }

  /// Uploaded
  ///
  /// Report the upload as finished. The server checks size, sha256 and magic bytes, then
  /// queues parsing (status ``uploaded``). 409 ``upload_missing`` if nothing was uploaded yet;
  /// 422 ``upload_invalid`` if the file is wrong (it is deleted and the book is ``failed``).
  ///
  /// `POST /api/v1/books/{book_id}/uploaded` (`books_uploaded`).
  Future<BookOut> uploaded({required String bookId, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}/uploaded',
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return BookOut.fromJson(response.data as Map<String, dynamic>);
  }
}

/// Endpoints tagged `chapters`.
class ChaptersApi {
  const ChaptersApi(this._dio);

  final Dio _dio;

  /// Chapter Text
  ///
  /// Display text of every sentence, with its paragraph index (``-1``: spoken intro).
  ///
  /// `GET /api/v1/chapters/{chapter_id}/text` (`chapters_text`).
  Future<ChapterTextOut> text({required String chapterId, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/chapters/${Uri.encodeComponent(chapterId)}/text',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return ChapterTextOut.fromJson(response.data as Map<String, dynamic>);
  }
}

/// Endpoints tagged `devices`.
class DevicesApi {
  const DevicesApi(this._dio);

  final Dio _dio;

  /// List Devices
  ///
  /// Active (not revoked) devices, most recently seen first.
  ///
  /// `GET /api/v1/devices` (`devices_list`).
  Future<List<DeviceOut>> list({CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/devices',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return (response.data as List<dynamic>)
        .map((e) => DeviceOut.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  /// Revoke Device
  ///
  /// Revoke a device. Revoking the current device is the same as logging out.
  ///
  /// `DELETE /api/v1/devices/{device_id}` (`devices_revoke`).
  Future<void> revoke({required String deviceId, CancelToken? cancelToken}) async {
    await _dio.request<void>(
      '/api/v1/devices/${Uri.encodeComponent(deviceId)}',
      options: Options(method: 'DELETE'),
      cancelToken: cancelToken,
    );
  }

  /// Set Push Token
  ///
  /// Set (or clear with null) the FCM token of one of the user's active devices.
  ///
  /// An FCM token belongs to one app install, so it is removed from any other device row.
  ///
  /// `PUT /api/v1/devices/{device_id}/push-token` (`devices_set_push_token`).
  Future<void> setPushToken({
    required PushTokenRequest body,
    required String deviceId,
    CancelToken? cancelToken,
  }) async {
    await _dio.request<void>(
      '/api/v1/devices/${Uri.encodeComponent(deviceId)}/push-token',
      data: body.toJson(),
      options: Options(method: 'PUT'),
      cancelToken: cancelToken,
    );
  }
}

/// Endpoints tagged `events`.
class EventsApi {
  const EventsApi(this._dio);

  final Dio _dio;

  /// Stream Events
  ///
  /// Live updates while the Processing screen (or a book's details) is open.
  ///
  /// `GET /api/v1/events` (`events_stream`).
  Future<Response<ResponseBody>> stream({CancelToken? cancelToken}) async {
    final response = await _dio.request<ResponseBody>(
      '/api/v1/events',
      options: Options(
        method: 'GET',
        responseType: ResponseType.stream,
        headers: const {'Accept': 'text/event-stream'},
      ),
      cancelToken: cancelToken,
    );
    return response;
  }
}

/// Endpoints tagged `lexicon`.
class LexiconApi {
  const LexiconApi(this._dio);

  final Dio _dio;

  /// Get Lexicon
  ///
  /// The book's own entries, or the global entries without ``book_id``.
  ///
  /// `GET /api/v1/lexicon` (`lexicon_get`).
  Future<LexiconOut> get_({String? bookId, CancelToken? cancelToken}) async {
    final query = <String, dynamic>{if (bookId != null) 'book_id': bookId};
    final response = await _dio.request<Object?>(
      '/api/v1/lexicon',
      queryParameters: query,
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return LexiconOut.fromJson(response.data as Map<String, dynamic>);
  }

  /// Put Lexicon
  ///
  /// Replace the entries of one scope (a book, or global when ``book_id`` is null).
  ///
  /// The entries are saved at once; the affected books (the book, or for a global edit every
  /// book in review or ready whose text mentions a changed term) are resegmented by a
  /// background job. Each emits ``book_resegmented`` when done; rendered chapters whose text
  /// changed become ``stale`` and are re-rendered at low priority.
  ///
  /// `PUT /api/v1/lexicon` (`lexicon_put`).
  Future<LexiconPutResponse> put({required LexiconPut body, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/lexicon',
      data: body.toJson(),
      options: Options(method: 'PUT'),
      cancelToken: cancelToken,
    );
    return LexiconPutResponse.fromJson(response.data as Map<String, dynamic>);
  }
}

/// Endpoints tagged `processing`.
class ProcessingApi {
  const ProcessingApi(this._dio);

  final Dio _dio;

  /// Processing Action
  ///
  /// ``pause`` / ``resume`` every render of the book; ``cancel`` its renders (a book not
  /// confirmed yet is deleted instead); ``retry`` a failed book (parse again) or the failed
  /// chapters of its renders; ``prioritize`` the book's remaining chapters.
  ///
  /// `POST /api/v1/processing/{book_id}/{action}` (`processing_action`).
  Future<ProcessingActionResult> action({
    required String bookId,
    required ProcessingAction action,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/processing/${Uri.encodeComponent(bookId)}/${Uri.encodeComponent(action.toJson())}',
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return ProcessingActionResult.fromJson(response.data as Map<String, dynamic>);
  }

  /// Get Processing
  ///
  /// One book's card plus per-chapter status, progress and ETA (any book, even finished).
  ///
  /// `GET /api/v1/processing/{book_id}` (`processing_get`).
  Future<ProcessingDetail> get_({required String bookId, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/processing/${Uri.encodeComponent(bookId)}',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return ProcessingDetail.fromJson(response.data as Map<String, dynamic>);
  }

  /// List Processing
  ///
  /// Unfinished books in processing order, with stage, progress and ETAs.
  ///
  /// Call it whenever the Processing screen opens and after every SSE (re)connect or
  /// ``resync`` event, then apply ``GET /events`` updates on top.
  ///
  /// `GET /api/v1/processing` (`processing_list`).
  Future<ProcessingList> list({CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/processing',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return ProcessingList.fromJson(response.data as Map<String, dynamic>);
  }
}

/// Endpoints tagged `progress`.
class ProgressApi {
  const ProgressApi(this._dio);

  final Dio _dio;

  /// Get Progress
  ///
  /// The saved listening position. 404 when the book is unknown or has no position yet.
  ///
  /// `GET /api/v1/books/{book_id}/progress` (`progress_get`).
  Future<ProgressOut> get_({required String bookId, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}/progress',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return ProgressOut.fromJson(response.data as Map<String, dynamic>);
  }

  /// Put Progress
  ///
  /// Save the position if ``updated_at`` is newer than the server's (last-write-wins).
  ///
  /// The response always carries the server's current position: when ``applied`` is false the
  /// client should adopt it. Also promotes rendering of the next chapters (lookahead).
  ///
  /// `PUT /api/v1/books/{book_id}/progress` (`progress_put`).
  Future<ProgressPutResponse> put({
    required ProgressIn body,
    required String bookId,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}/progress',
      data: body.toJson(),
      options: Options(method: 'PUT'),
      cancelToken: cancelToken,
    );
    return ProgressPutResponse.fromJson(response.data as Map<String, dynamic>);
  }
}

/// Endpoints tagged `renders`.
class RendersApi {
  const RendersApi(this._dio);

  final Dio _dio;

  /// Chapter Audio
  ///
  /// Presigned URLs (1 hour) for a finished chapter; 409 ``not_ready`` otherwise. Request
  /// new URLs when they expire; ``chapter_key`` changes when the chapter is re-rendered.
  ///
  /// `GET /api/v1/renders/{render_id}/chapters/{chapter_id}/audio` (`renders_chapter_audio`).
  Future<ChapterAudioUrls> chapterAudio({
    required String renderId,
    required String chapterId,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/renders/${Uri.encodeComponent(renderId)}/chapters/${Uri.encodeComponent(chapterId)}/audio',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return ChapterAudioUrls.fromJson(response.data as Map<String, dynamic>);
  }

  /// Create Render
  ///
  /// Render a ``ready`` book with another voice (background priority). 409
  /// ``render_exists`` if the book already has an active render with this voice; a cancelled
  /// one is resumed.
  ///
  /// `POST /api/v1/books/{book_id}/renders` (`renders_create`).
  Future<RenderCreated> create({
    required RenderCreate body,
    required String bookId,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/books/${Uri.encodeComponent(bookId)}/renders',
      data: body.toJson(),
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return RenderCreated.fromJson(response.data as Map<String, dynamic>);
  }

  /// Get Render
  ///
  /// Per-chapter status and progress (characters) of a render.
  ///
  /// `GET /api/v1/renders/{render_id}` (`renders_get`).
  Future<RenderOut> get_({required String renderId, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/renders/${Uri.encodeComponent(renderId)}',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return RenderOut.fromJson(response.data as Map<String, dynamic>);
  }

  /// Prioritize Chapter
  ///
  /// The user opened a chapter without audio: render it next.
  ///
  /// `POST /api/v1/renders/{render_id}/chapters/{chapter_id}/prioritize` (`renders_prioritize_chapter`).
  Future<ChapterPrioritized> prioritizeChapter({
    required String renderId,
    required String chapterId,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/renders/${Uri.encodeComponent(renderId)}/chapters/${Uri.encodeComponent(chapterId)}/prioritize',
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return ChapterPrioritized.fromJson(response.data as Map<String, dynamic>);
  }

  /// Update Render
  ///
  /// Make this render the book's default (the previous default is unset), or unset it.
  ///
  /// `PATCH /api/v1/renders/{render_id}` (`renders_update`).
  Future<RenderOut> update({
    required RenderUpdate body,
    required String renderId,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/renders/${Uri.encodeComponent(renderId)}',
      data: body.toJson(),
      options: Options(method: 'PATCH'),
      cancelToken: cancelToken,
    );
    return RenderOut.fromJson(response.data as Map<String, dynamic>);
  }
}

/// Endpoints tagged `settings`.
class SettingsApi {
  const SettingsApi(this._dio);

  final Dio _dio;

  /// Get Notifications
  ///
  /// Notification preferences (defaults until first saved).
  ///
  /// `GET /api/v1/settings/notifications` (`settings_get_notifications`).
  Future<NotificationPrefs> getNotifications({CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/settings/notifications',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return NotificationPrefs.fromJson(response.data as Map<String, dynamic>);
  }

  /// Put Notifications
  ///
  /// Replace the notification preferences; returns the saved value.
  ///
  /// `PUT /api/v1/settings/notifications` (`settings_put_notifications`).
  Future<NotificationPrefs> putNotifications({
    required NotificationPrefs body,
    CancelToken? cancelToken,
  }) async {
    final response = await _dio.request<Object?>(
      '/api/v1/settings/notifications',
      data: body.toJson(),
      options: Options(method: 'PUT'),
      cancelToken: cancelToken,
    );
    return NotificationPrefs.fromJson(response.data as Map<String, dynamic>);
  }
}

/// Endpoints tagged `voices`.
class VoicesApi {
  const VoicesApi(this._dio);

  final Dio _dio;

  /// Create Voice
  ///
  /// Create a preset voice. ``kind=cloned`` returns 501 until voice cloning (Phase 3).
  ///
  /// `POST /api/v1/voices` (`voices_create`).
  Future<VoiceOut> create({required VoiceCreate body, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/voices',
      data: body.toJson(),
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return VoiceOut.fromJson(response.data as Map<String, dynamic>);
  }

  /// Get Preview
  ///
  /// Presigned URL (1 hour) of the voice's preview; 404 until it has been rendered.
  ///
  /// `GET /api/v1/voices/{voice_id}/preview` (`voices_get_preview`).
  Future<VoicePreviewUrl> getPreview({required String voiceId, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/voices/${Uri.encodeComponent(voiceId)}/preview',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return VoicePreviewUrl.fromJson(response.data as Map<String, dynamic>);
  }

  /// List Voices
  ///
  /// `GET /api/v1/voices` (`voices_list`).
  Future<List<VoiceOut>> list({CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/voices',
      options: Options(method: 'GET'),
      cancelToken: cancelToken,
    );
    return (response.data as List<dynamic>)
        .map((e) => VoiceOut.fromJson(e as Map<String, dynamic>))
        .toList();
  }

  /// Request Preview
  ///
  /// Render a sample sentence (highest priority). Poll ``voices_get_preview`` for the URL.
  ///
  /// `POST /api/v1/voices/{voice_id}/preview` (`voices_preview`).
  Future<VoicePreviewRequested> preview({required String voiceId, CancelToken? cancelToken}) async {
    final response = await _dio.request<Object?>(
      '/api/v1/voices/${Uri.encodeComponent(voiceId)}/preview',
      options: Options(method: 'POST'),
      cancelToken: cancelToken,
    );
    return VoicePreviewRequested.fromJson(response.data as Map<String, dynamic>);
  }
}

/// All endpoints, grouped by tag. Paths are relative to the dio `baseUrl`.
class KiokuApi {
  KiokuApi(Dio dio)
    : auth = AuthApi(dio),
      bookmarks = BookmarksApi(dio),
      books = BooksApi(dio),
      chapters = ChaptersApi(dio),
      devices = DevicesApi(dio),
      events = EventsApi(dio),
      lexicon = LexiconApi(dio),
      processing = ProcessingApi(dio),
      progress = ProgressApi(dio),
      renders = RendersApi(dio),
      settings = SettingsApi(dio),
      voices = VoicesApi(dio);

  final AuthApi auth;
  final BookmarksApi bookmarks;
  final BooksApi books;
  final ChaptersApi chapters;
  final DevicesApi devices;
  final EventsApi events;
  final LexiconApi lexicon;
  final ProcessingApi processing;
  final ProgressApi progress;
  final RendersApi renders;
  final SettingsApi settings;
  final VoicesApi voices;
}

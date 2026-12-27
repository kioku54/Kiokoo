# Text normalization review

Review of the Vietnamese `text_tts` produced from real books: the 14 Vietnamese works of the
corpus in `backend/tests/corpus/manifest.toml` (Wikisource vi exports: Truyện Kiều, Lục Vân Tiên,
Chinh phụ ngâm, Cung oán ngâm khúc, Tắt đèn, Làm đĩ, Lều chõng, Việc làng, Nửa chừng xuân,
Hoàng Lê nhất thống chí, Việt Nam phong tục, Đông Dương ngày xưa và ngày nay, Hiến pháp 1946,
Luật Thủ đô 2012). The findings below were written by hand; everything between the
`GENERATED` markers is rewritten by `tests/corpus/textnorm_review.py`.

## Fixed while building the corpus

Each fix has a small synthetic regression test in `tests/unit/ingest/test_html_text.py` or
`tests/unit/textnorm/test_normalization_cases.py`.

| Problem on real books | Example (before) | Fix |
|---|---|---|
| Verse line numbers of Wikisource poems were read as text (650 in Truyện Kiều, 400+ in Lục Vân Tiên, ~100 in Chinh phụ ngâm and Cung oán) | `1265Đoạn này đến thứ Nguyệt Nga` → `một nghìn hai trăm sáu mươi lăm Đoạn này…` | ingest drops purely numeric inline markers that are floated/absolutely positioned, carry a line/page-number class or `epub:type="pagebreak"`, or whose id names their own number (`id="dong10"` → `10`) |
| Footnote back-links (`↑`, `↩`) were kept in end-of-chapter notes | `↑ Hai tám: 16 tuổi` | `<a>` whose text is only a back-link arrow, or with `epub:type`/`role` `backlink`, is dropped like a note reference |
| Section numbers set as plain paragraphs were not read | `VIII`, `- III -`, `II. -`, `IV.– PHỤNG-SỰ TỔ-TÔN` stayed as letters | a text that is only a Roman numeral (optionally framed by dashes / `.:)`), or starts with `<numeral>.–`, is read as a number |
| Dates with a two-digit year read as two ranges | `Ngày 21-2-39` → `hai mươi mốt đến hai đến ba mươi chín` | `d-m-yy` and `d/m/yy` are dates (`ngày hai mươi mốt tháng hai năm ba mươi chín`); dotted `1.2.10` stays a section/version number |
| `v.v...` before a new sentence lost the full stop, so two sentences ran together | `tham-quân v.v... Thế là` → `tham-quân vân vân Thế là` | `v.v.` / `v.v...` followed by a capitalised word expands to `vân vân.` |
| Latin eth `Ð` (U+00D0) used for `Đ` by legacy converters | `Ðông phong`, `Ðó là` (Chinh phụ ngâm, Nửa chừng xuân) | for Vietnamese, `Ð`/`ð` are folded to `Đ`/`đ` in `text_tts` (display text unchanged) |
| Spaced footnote markers not removed | `năm ngày ( * )` | `( * )`, `[ 1 ]` are removed like `(*)`, `[1]` |
| Invisible bidi marks (LRM U+200E…) left in text | `· \u200eKhiếu nại` | removed with the other zero-width characters (ingest and textnorm) |

These fixes change `text_tts`, so a `resegment` of an existing book containing such text marks
the affected chapters stale (expected; there is no normalizer version).

## Top remaining issues (recommendations, behaviour unchanged)

1. **WS Export front/back matter becomes chapters.** Every Wikisource book starts with a
   "Bìa trong" title page and ends with "Giới thiệu" (contributor user names such as
   `Tranminh360`, `~2026-59274-63`, licence text and URLs read aloud). Project Gutenberg books end
   with the 16k-character licence chapter; Standard Ebooks have Imprint / Colophon /
   Uncopyright. Chapters follow the TOC by design, so the parser keeps them; suggest marking such
   chapters (EPUB landmarks / `epub:type` frontmatter/backmatter, known titles) as *skipped by
   default* in the review screen. **Done (title heuristic):** `GET /books/{id}` chapters carry
   `selected`, false for front/back matter (`backend/app/ingest/matter.py`).
2. **Hán characters** (477 segments in Chinh phụ ngâm, some in Hoàng Lê, Cung oán) are sent to the
   TTS engine, which cannot read them. Suggest dropping segments that are only CJK for a
   Vietnamese voice (or reading the Hán-Việt line next to them only). **Done:** CJK never
   reaches `text_tts` for Vietnamese books; a `reading (漢字)` gloss is dropped silently, other
   Hán text is dropped with one `textnorm.cjk_dropped` warning per chapter
   (`backend/app/textnorm/cjk.py`). Hán-only lines have nothing to read, so they produce no
   segment (and are not shown in read-along either).
3. **Legal document numbers** `51/2001/QH10`, `29/2000/PL-UBTVQH` become
   `năm mươi mốt/hai nghìn không trăm linh một/QH mười` (slash and acronym left). Needs a rule
   for chained `a/b/XX` numbers (read `trên` or pause) plus lexicon entries for `QH`, `UBTVQH`, `PL`.
   **Done:** read `số <n>, năm <year>, <code spelled>` (`51/2001/QH10` → `số năm mươi mốt, năm
   hai nghìn không trăm linh một, quy hát mười`), see `backend/app/textnorm/legal.py`.
4. **Hyphenated old orthography** (`xã-hội`, `tàn-phá`, `Bắc-hà`): 5,602 of 29,552 segments
   contain `letter-letter` hyphens. Check how the engine handles them; if it pauses or reads the
   hyphen, replace hyphens between two Vietnamese syllables with a space in `text_tts`.
5. **All-caps lines** (1,595 segments: `CHƯƠNG THỨ IV`, `VIỆC TẾ TỰ`, French title pages). If the
   engine spells all-caps words, lower-case all-caps words that are valid Vietnamese syllables.
6. **Leftover symbols**: `·` (209, Wikisource navigation boxes), `=` / `＝` (79, glossaries such as
   `Kiến-văn = điều biết mới`), `•` (9, `1•)` list markers). Suggest `=` → `là`, and dropping
   `·`/`•` in `text_tts`.
7. **Ambiguous numbers to decide on**: `0$20` (Indochinese piastre amount) → `không đô la hai
   mươi`; French ordinals `1er` → `một er`; hyphenated codes `2026-59274-63` → `… đến … đến …`
   (a chained `a-b-c` that is not a date should not be read as ranges); Roman years `MCMXXVI` and
   regnal numbers `Louis XIV` stay as letters (lexicon or a "year in Roman numerals" rule).
8. **Single-letter place/person initials** (`làng K.Q.`, `M.H.`, `Ng.Y.`, `B.X.`, 40+ tokens, see
   the frequency list): fine for most engines (read letter by letter), but worth a listening test;
   `V.Đ.`/`B.X.` must not be read as Roman numerals (they are not today).
9. **Foreign words** (French dominates: `Hanoï`, `Tonkin`, `Cochinchine`, `Majesté`, `août`,
   `Février`; names `Sisowath`, `Pigneau de Béhaine`): lexicon candidates, see the frequency list.
10. **End-of-chapter note lists** (Wikisource "Chú thích", Gibbon's footnote sections with
    `(return)` links) are read as part of the chapter. Pop-up `<aside>` notes are already skipped;
    whether note *lists* should be read is a product decision.

<!-- BEGIN GENERATED (tests/corpus/textnorm_review.py) -->

Generated on 2026-12-25 from 14 Vietnamese books, 29,552 segments (empty lexicon, `segment_max_chars` default). Regenerate with `uv run python -I tests/corpus/textnorm_review.py`.

## Corpus-wide flag counts

| book | segments | digit left | symbol | Hán | roman | foreign | abbr | URL | check-* |
|---|---|---|---|---|---|---|---|---|---|
| vi-chinh-phu-ngam | 956 | 0 | 0 | 477 | 0 | 0 | 0 | 0 | 0 |
| vi-cung-oan-1905 | 445 | 0 | 0 | 9 | 0 | 15 | 8 | 0 | 1 |
| vi-dong-duong | 938 | 0 | 77 | 0 | 4 | 149 | 19 | 0 | 2 |
| vi-hien-phap-1946 | 242 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| vi-hoang-le | 4565 | 0 | 10 | 4 | 0 | 2 | 1 | 0 | 0 |
| vi-lam-di | 480 | 0 | 0 | 0 | 0 | 19 | 0 | 0 | 0 |
| vi-leu-chong | 4317 | 0 | 0 | 0 | 0 | 6 | 2 | 0 | 0 |
| vi-luat-thu-do-2012 | 265 | 0 | 32 | 0 | 0 | 1 | 3 | 0 | 2 |
| vi-luc-van-tien | 2427 | 0 | 0 | 1 | 0 | 1 | 0 | 0 | 0 |
| vi-nua-chung-xuan | 3974 | 0 | 2 | 0 | 0 | 1 | 2 | 0 | 0 |
| vi-tat-den | 1838 | 0 | 0 | 0 | 0 | 1 | 1 | 0 | 0 |
| vi-truyen-kieu | 3255 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| vi-viec-lang | 996 | 0 | 0 | 0 | 0 | 1 | 22 | 0 | 0 |
| vi-viet-nam-phong-tuc | 4854 | 0 | 1 | 1 | 1 | 29 | 0 | 0 | 0 |

## Sample: Numbers (40 of 478 distinct)

| # | book | input (`text_display`) | output (`text_tts`) | flags |
|---|---|---|---|---|
| 1 | luc-van-tien | Hai tám: 16 tuổi | Hai tám: mười sáu tuổi | – |
| 2 | cung-oan-1905 | Divisé en 5 chants et suivi d'une table analytique traduite en français | Divisé en năm chants et suivi d'une table analytique traduite en français | foreign Divisé, analytique, chants, français, suivi, table |
| 3 | tat-den | Phụ lục 1 | Phụ lục một | – |
| 4 | lam-di | Số 200 | Số hai trăm | – |
| 5 | leu-chong | Chương 1 | Chương một | – |
| 6 | viec-lang | Té ra cái mình con gà, hắn đã băm được 92 miếng. Lăng Vân cười và hỏi tôi: | Té ra cái mình con gà, hắn đã băm được chín mươi hai miếng. Lăng Vân cười và hỏi tôi: | – |
| 7 | nua-chung-xuan | Khi ra tới nhà ga Hà Nội, Mai ngước mắt nhìn lên cái đồng hồ to tướng, to bằng cái mặt nguyệt chùa làng Mai, thì hai cái kim đen nháy mới trỏ 12 giờ trưa. | Khi ra tới nhà ga Hà Nội, Mai ngước mắt nhìn lên cái đồng hồ to tướng, to bằng cái mặt nguyệt chùa làng Mai, thì hai cái kim đen nháy mới trỏ mười hai giờ trưa. | – |
| 8 | hoang-le | BÁO CHÍ BẮC KỲ SỐ 266 NGÀY | BÁO CHÍ BẮC KỲ SỐ hai trăm sáu mươi sáu NGÀY | – |
| 9 | viet-nam-phong-tuc | Nhà nghèo nuôi con lấy, nhà giầu nuôi vú cho con. Có người cho vú đem con về nhà nuôi. Cho bú độ ba bốn tháng thì cho ăn cơm, và vẫn còn cho bú đến 3, 4 tuổi mới thôi. | Nhà nghèo nuôi con lấy, nhà giầu nuôi vú cho con. Có người cho vú đem con về nhà nuôi. Cho bú độ ba bốn tháng thì cho ăn cơm, và vẫn còn cho bú đến ba, bốn tuổi mới thôi. | – |
| 10 | dong-duong | Ước chừng 2400 năm nay, những dân-tộc ở về phía Tây-Bắc tràn xuống rất nhiều. Trước nhất là những người Mông-Ca-Me | Ước chừng hai nghìn bốn trăm năm nay, những dân-tộc ở về phía Tây-Bắc tràn xuống rất nhiều. Trước nhất là những người Mông-Ca-Me | – |
| 11 | hien-phap-1946 | Điều thứ 1 | Điều thứ nhất | – |
| 12 | luat-thu-do-2012 | Điều 1. Phạm vi điều chỉnh | Điều một. Phạm vi điều chỉnh | – |
| 13 | luc-van-tien | Thái công: , già hơn 70 tuổi vẫn ngồi câu cá ở bờ sông Vị. Chu Văn Vương nhân đi săn gặp ông, bèn đón ông về kinh, tôn làm thầy. Ông giúp Văn Vương và con là Vũ Vương dựng nghiệp nhà Chu | Thái công: , già hơn bảy mươi tuổi vẫn ngồi câu cá ở bờ sông Vị. Chu Văn Vương nhân đi săn gặp ông, bèn đón ông về kinh, tôn làm thầy. Ông giúp Văn Vương và con là Vũ Vương dựng nghiệp nhà Chu | – |
| 14 | cung-oan-1905 | PRIX... 0$20 | PRIX... không đô la hai mươi | abbr PRIX; check currency |
| 15 | tat-den | Xem ý nó cũng mến cháu, tôi muốn xin các bác cho nó nuôi giúp con Tỉu, đến năm nó 12 tuổi thì lại trả bác. | Xem ý nó cũng mến cháu, tôi muốn xin các bác cho nó nuôi giúp con Tỉu, đến năm nó mười hai tuổi thì lại trả bác. | – |
| 16 | lam-di | 1939 tại nhà in MaiLinh – Hanoi | một nghìn chín trăm ba mươi chín tại nhà in MaiLinh – Hanoi | foreign Hanoi, MaiLinh |
| 17 | leu-chong | Nguyên văn đăng trên báo Thời vụ và xuất bản lần đầu (1941, NXB Mai Lĩnh) không có chữ "các" | Nguyên văn đăng trên báo Thời vụ và xuất bản lần đầu (một nghìn chín trăm bốn mươi mốt, nhà xuất bản Mai Lĩnh) không có chữ "các" | – |
| 18 | viec-lang | Hôm ấy nhân bữa 25 tháng một. Theo lệ mọi ngày, ông chủ nhà trọ của tôi vừa ở trên giường xuống đất, mắt nhắm mắt mở, chạy luôn ngay ra trước chuồng gà để rước gà ra. Quái lạ! | Hôm ấy nhân bữa hai mươi lăm tháng một. Theo lệ mọi ngày, ông chủ nhà trọ của tôi vừa ở trên giường xuống đất, mắt nhắm mắt mở, chạy luôn ngay ra trước chuồng gà để rước gà ra. Quái lạ! | – |
| 19 | nua-chung-xuan | Mà mãi 1 giờ 50 mới có xe hỏa đi Phúc Yên. Trước khi từ biệt chị, Huy đã mở quyển sổ tay có bảng giờ xe chạy ra xem và dặn chị kỹ càng. | Mà mãi một giờ năm mươi mới có xe hỏa đi Phúc Yên. Trước khi từ biệt chị, Huy đã mở quyển sổ tay có bảng giờ xe chạy ra xem và dặn chị kỹ càng. | – |
| 20 | hoang-le | THÁNG BẢY DƯƠNG LỊCH. 1945. | THÁNG BẢY DƯƠNG LỊCH. một nghìn chín trăm bốn mươi lăm. | – |
| 21 | viet-nam-phong-tuc | Con ngã giật mình, luộc một cái trứng gà, con trai thì cắt làm bảy miếng, con gái thì cắt làm chín miếng, và 7 hay là 9 nắm cơm, hú vía cho nó rồi cho nó ăn thì nó khỏi sợ. | Con ngã giật mình, luộc một cái trứng gà, con trai thì cắt làm bảy miếng, con gái thì cắt làm chín miếng, và bảy hay là chín nắm cơm, hú vía cho nó rồi cho nó ăn thì nó khỏi sợ. | – |
| 22 | dong-duong | Dân-tộc này trước đây độ 25 thế-kỷ đã lập thành một nước, ngày nay là tỉnh Chiết-Giang (Tchékiang), ở về phía Nam cửa sông Dương-tử-giang (Yanh-tsé-Kiang). | Dân-tộc này trước đây độ hai mươi lăm thế-kỷ đã lập thành một nước, ngày nay là tỉnh Chiết-Giang (Tchékiang), ở về phía Nam cửa sông Dương-tử-giang (Yanh-tsé-Kiang). | foreign Tchékiang, tsé |
| 23 | hien-phap-1946 | Tất cả công dân Việt Nam, từ 18 tuổi trở lên, không phân biệt gái trai, đều có quyền bầu cử, trừ những người mất trí và những người mất công quyền. | Tất cả công dân Việt Nam, từ mười tám tuổi trở lên, không phân biệt gái trai, đều có quyền bầu cử, trừ những người mất trí và những người mất công quyền. | – |
| 24 | luat-thu-do-2012 | 1. Thủ đô nước Cộng hoà xã hội chủ nghĩa Việt Nam là Hà Nội. | một. Thủ đô nước Cộng hoà xã hội chủ nghĩa Việt Nam là Hà Nội. | – |
| 25 | luc-van-tien | Châu Diệc: Kinh Dịch đời Chu. Sách có 64 quẻ, 384 hào. Thời xưa sách dùng vào việc bói toán | Châu Diệc: Kinh Dịch đời Chu. Sách có sáu mươi tư quẻ, ba trăm tám mươi tư hào. Thời xưa sách dùng vào việc bói toán | – |
| 26 | cung-oan-1905 | HUÉ. – 1905 | HUÉ. – một nghìn chín trăm linh năm | – |
| 27 | lam-di | ngoài 3000 cuốn giấy thường có | ngoài ba nghìn cuốn giấy thường có | – |
| 28 | leu-chong | Lều của Vân Hạc ở số 31, nằm ngay đầu dòng thứ tư, giáp với bức rào của nhà Thập đạo. | Lều của Vân Hạc ở số ba mươi mốt, nằm ngay đầu dòng thứ tư, giáp với bức rào của nhà Thập đạo. | – |
| 29 | viec-lang | Lễ xong, con gà của ông chủ nhà tôi cân được 7 cân. Ông ấy sung sướng bảo tôi: | Lễ xong, con gà của ông chủ nhà tôi cân được bảy cân. Ông ấy sung sướng bảo tôi: | – |
| 30 | nua-chung-xuan | Trong hai năm, mỗi lần nghỉ lễ, hoặc nghỉ hè, Lộc về chơi nhà đều gặp Mai. Khi ấy Mai mới 11 tuổi mà Lộc thì đã lớn, và theo học ở lớp ba trường Trung học Tây. | Trong hai năm, mỗi lần nghỉ lễ, hoặc nghỉ hè, Lộc về chơi nhà đều gặp Mai. Khi ấy Mai mới mười một tuổi mà Lộc thì đã lớn, và theo học ở lớp ba trường Trung học Tây. | – |
| 31 | hoang-le | Bấy giờ là năm thứ 38 hiệu Cảnh-hưng, vừa gặp có khoa thi hương. Đến kỳ thứ ba, Sâm lấy hai câu: " Sơn xuyên anh dục, hà hải tú chung " để ra đầu đề cho các thí-sinh. | Bấy giờ là năm thứ ba mươi tám hiệu Cảnh-hưng, vừa gặp có khoa thi hương. Đến kỳ thứ ba, Sâm lấy hai câu: " Sơn xuyên anh dục, hà hải tú chung " để ra đầu đề cho các thí-sinh. | – |
| 32 | viet-nam-phong-tuc | 4) chở năm tháng, gọi là Tiểu-Công. 5) chở ba tháng, gọi là Ti-Ma. | bốn) chở năm tháng, gọi là Tiểu-Công. năm) chở ba tháng, gọi là Ti-Ma. | – |
| 33 | dong-duong | Ước chừng 2260 năm nay, nước này bị nước Chu (Tch'ou) ở bên láng-diềng tàn-phá, còn dân-sự bị đuổi về phía Nam. | Ước chừng hai nghìn hai trăm sáu mươi năm nay, nước này bị nước Chu (Tch'ou) ở bên láng-diềng tàn-phá, còn dân-sự bị đuổi về phía Nam. | foreign Tch |
| 34 | hien-phap-1946 | Người ứng cử phải là người có quyền bầu cử, phải ít ra là 21 tuổi, và phải biết đọc, biết viết chữ quốc ngữ. Công dân tại ngũ cũng có quyền bầu cử và ứng cử. | Người ứng cử phải là người có quyền bầu cử, phải ít ra là hai mươi mốt tuổi, và phải biết đọc, biết viết chữ quốc ngữ. Công dân tại ngũ cũng có quyền bầu cử và ứng cử. | – |
| 35 | luat-thu-do-2012 | Điều 3. Giải thích từ ngữ | Điều ba. Giải thích từ ngữ | – |
| 36 | luc-van-tien | Nhị thập tứ hiếu: 24 gương hiếu xưa | Nhị thập tứ hiếu: hai mươi tư gương hiếu xưa | – |
| 37 | cung-oan-1905 | 1. – Những tiếng nào có dấu hoa thị là nói bóng có sự-tích; ta đương nhặt lấy chong các chuyện, đặt thành quyển tự-vị, sẽ in sau; hễ ai muốn biết thì cha ở đấy. | một. – Những tiếng nào có dấu hoa thị là nói bóng có sự-tích; ta đương nhặt lấy chong các chuyện, đặt thành quyển tự-vị, sẽ in sau; hễ ai muốn biết thì cha ở đấy. | – |
| 38 | lam-di | 100 cuốn bouffant và 4 cuốn | một trăm cuốn bouffant và bốn cuốn | foreign bouffant |
| 39 | nua-chung-xuan | - Thưa cụ, cháu cũng chỉ biết có chữ tên Nguyễn Lộc và chữ số nhà 244 mà thôi. | - Thưa cụ, cháu cũng chỉ biết có chữ tên Nguyễn Lộc và chữ số nhà hai trăm bốn mươi tư mà thôi. | – |
| 40 | hoang-le | Có người đến cách hàng năm mới lại gặp mặt, Cán cũng nhớ họ, nhớ tên, kể lại chuyện cũ vanh-vách. Hồi đó Sâm có sai quan Hàn-lâm làm những bài tụng 16 câu một, để quan A-bảo dạy Cán học miệng. | Có người đến cách hàng năm mới lại gặp mặt, Cán cũng nhớ họ, nhớ tên, kể lại chuyện cũ vanh-vách. Hồi đó Sâm có sai quan Hàn-lâm làm những bài tụng mười sáu câu một, để quan A-bảo dạy Cán học miệng. | – |

## Sample: Dates and times (30 of 135 distinct)

| # | book | input (`text_display`) | output (`text_tts`) | flags |
|---|---|---|---|---|
| 41 | luc-van-tien | Lục Vân Tiên truyện ấn bản Giáp Tuất do Duy Minh Thị phát hành năm 1874 | Lục Vân Tiên truyện ấn bản Giáp Tuất do Duy Minh Thị phát hành năm một nghìn tám trăm bảy mươi tư | – |
| 42 | tat-den | Tương lai số 1 - 27.9.1936 | Tương lai số một - ngày hai mươi bảy tháng chín năm một nghìn chín trăm ba mươi sáu | – |
| 43 | lam-di | Ngày 21-2-39 | Ngày hai mươi mốt tháng hai năm ba mươi chín | – |
| 44 | leu-chong | Thời vụ số 109 ra ngày 10-3-1939. | Thời vụ số một trăm linh chín ra ngày mười tháng ba năm một nghìn chín trăm ba mươi chín. | – |
| 45 | viec-lang | Thấm thoát đến ngày 29 tháng một. Sáng sớm hôm ấy, sau khi ra chuồng thăm gà, ông ta liền sai người nhà quét dọn suốt cả nhà trên nhà dưới, rồi đi gánh nước đổ thêm vào bể. | Thấm thoát đến ngày hai mươi chín tháng một. Sáng sớm hôm ấy, sau khi ra chuồng thăm gà, ông ta liền sai người nhà quét dọn suốt cả nhà trên nhà dưới, rồi đi gánh nước đổ thêm vào bể. | – |
| 46 | hoang-le | 7-7-1944 VÀ SỐ 273 NGÀY | ngày bảy tháng bảy năm một nghìn chín trăm bốn mươi tư VÀ SỐ hai trăm bảy mươi ba NGÀY | – |
| 47 | viet-nam-phong-tuc | An-Nam ta kể từ lúc có nước đến giờ thì đã có ngoại 4.000 năm. Song về đời Hồng-Bàng thì còn là một nước tối cổ, tục khi đó hẳn cũng như Mường Mán bây giờ. | An-Nam ta kể từ lúc có nước đến giờ thì đã có ngoại bốn nghìn năm. Song về đời Hồng-Bàng thì còn là một nước tối cổ, tục khi đó hẳn cũng như Mường Mán bây giờ. | – |
| 48 | dong-duong | – Tình hình xã-hội trong xứ về năm 1860. | – Tình hình xã-hội trong xứ về năm một nghìn tám trăm sáu mươi. | – |
| 49 | hien-phap-1946 | Nghị viện nhân dân mỗi năm họp hai lần do Ban thường vụ triệu tập vào tháng 5 và tháng 11 dương lịch. | Nghị viện nhân dân mỗi năm họp hai lần do Ban thường vụ triệu tập vào tháng năm và tháng mười một dương lịch. | – |
| 50 | luat-thu-do-2012 | Căn cứ Hiến pháp nước Cộng hòa xã hội chủ nghĩa Việt Nam năm 1992 đã được sửa đổi, | Căn cứ Hiến pháp nước Cộng hòa xã hội chủ nghĩa Việt Nam năm một nghìn chín trăm chín mươi hai đã được sửa đổi, | – |
| 51 | lam-di | Sách này in xong ngày 1er Février | Sách này in xong ngày một er Février | foreign Février |
| 52 | leu-chong | Thi hội năm nay bắt đầu từ ngày 18 tháng ba, trường thi lập ở phường Phú Thứ. Quanh trường đều có tường gạch bao bọc. | Thi hội năm nay bắt đầu từ ngày mười tám tháng ba, trường thi lập ở phường Phú Thứ. Quanh trường đều có tường gạch bao bọc. | – |
| 53 | hoang-le | 26-10-1944 IN TẠI NHÀ IN MAI- | ngày hai mươi sáu tháng mười năm một nghìn chín trăm bốn mươi tư IN TẠI NHÀ IN MAI- | – |
| 54 | viet-nam-phong-tuc | Hôm ông ấy chết là ngày mồng 5 tháng ba. Người xứ đó thương ông ấy, cứ mỗi năm đến ngày ấy thì cấm đốt lửa ba ngày mà bắt đầu từ hôm mồng ba, chỉ ăn đồ lạnh đã nấu sẵn mà thôi. | Hôm ông ấy chết là ngày mồng năm tháng ba. Người xứ đó thương ông ấy, cứ mỗi năm đến ngày ấy thì cấm đốt lửa ba ngày mà bắt đầu từ hôm mồng ba, chỉ ăn đồ lạnh đã nấu sẵn mà thôi. | – |
| 55 | dong-duong | Người ta tính ước chừng có tám triệu người Diến-Điện, ba triệu người Cao-Miên, mà ở nước Xiêm có đến 300.000 người, một triệu người Mã-lai ở Mã-lai-di, một triệu người " Ấn-độ ở đảo ", | Người ta tính ước chừng có tám triệu người Diến-Điện, ba triệu người Cao-Miên, mà ở nước Xiêm có đến ba trăm nghìn người, một triệu người Mã-lai ở Mã-lai-di, một triệu người " Ấn-độ ở đảo ", | – |
| 56 | luat-thu-do-2012 | bổ sung một số điều theo Nghị quyết số 51/2001/QH10; | bổ sung một số điều theo Nghị quyết số năm mươi mốt/hai nghìn không trăm linh một/QH mười; | symbol `/`; abbr QH; check slash |
| 57 | lam-di | Huê, ngày 13 Août 1936 | Huê, ngày mười ba Août một nghìn chín trăm ba mươi sáu | – |
| 58 | hoang-le | LĨNH HÀ-NỘI. XONG NGÀY 15 | LĨNH HÀ-NỘI. XONG NGÀY mười lăm | – |
| 59 | viet-nam-phong-tuc | 6.– Tết Trung-Thu. Rằm tháng 8 là Tết Trung Thu. Tết này ta thường gọi là Tết trẻ con, nhưng có nhà tổn phí nhiều lắm. | sáu.– Tết Trung-Thu. Rằm tháng tám là Tết Trung Thu. Tết này ta thường gọi là Tết trẻ con, nhưng có nhà tổn phí nhiều lắm. | – |
| 60 | dong-duong | Vì thế nên độ sáu mươi năm nay, là năm 1875, nước Pháp cống nước Nam những tàu chiến, trong tàu có nhiều quan võ Pháp nữa. | Vì thế nên độ sáu mươi năm nay, là năm một nghìn tám trăm bảy mươi lăm, nước Pháp cống nước Nam những tàu chiến, trong tàu có nhiều quan võ Pháp nữa. | – |
| 61 | luat-thu-do-2012 | đ) Biệt thự cũ và các công trình kiến trúc khác xây dựng trước năm 1954; | đ) Biệt thự cũ và các công trình kiến trúc khác xây dựng trước năm một nghìn chín trăm năm mươi tư; | – |
| 62 | lam-di | Tôi có nhận được thơ ngài viết cho tôi ngày 9 août, lấy làm cảm động lắm, vì thấy ít có một người tu hành mà lại lưu tâm đến việc đời như ngài. | Tôi có nhận được thơ ngài viết cho tôi ngày chín août, lấy làm cảm động lắm, vì thấy ít có một người tu hành mà lại lưu tâm đến việc đời như ngài. | – |
| 63 | hoang-le | Rồi Sâm tắt thở. Bữa ấy nhằm ngày 13 tháng 9, năm Nhâm-dần. Sâm, sống 44 tuổi, làm Chúa được 16 năm. | Rồi Sâm tắt thở. Bữa ấy nhằm ngày mười ba tháng chín, năm Nhâm-dần. Sâm, sống bốn mươi tư tuổi, làm Chúa được mười sáu năm. | – |
| 64 | viet-nam-phong-tuc | 8.– Tết Trùng-thập. Mồng mười tháng 10 là tết trùng thập. Tết ấy phần nhiều là các nhà đồng cốt và nhà thầy thuốc mới ăn thôi. | tám.– Tết Trùng-thập. Mồng mười tháng mười là tết trùng thập. Tết ấy phần nhiều là các nhà đồng cốt và nhà thầy thuốc mới ăn thôi. | – |
| 65 | dong-duong | Người An-nam có đến ba phần tư cái số 20.000.000 nhân-dân trong xứ này. | Người An-nam có đến ba phần tư cái số hai mươi triệu nhân-dân trong xứ này. | – |
| 66 | luat-thu-do-2012 | công trình kiến trúc khác xây dựng trước năm 1954 và các giá trị văn hóa phi vật thể quy định tại các điểm d, đ và e khoản 2 Điều này. | công trình kiến trúc khác xây dựng trước năm một nghìn chín trăm năm mươi tư và các giá trị văn hóa phi vật thể quy định tại các điểm d, đ và e khoản hai Điều này. | – |
| 67 | lam-di | Trước khi đến nỗi thế, hẳn họ cũng đã là người tử tế! Ừ, ít ra thì cũng phải sống ở gia đình cho đến năm 17, 18 rồi có truỵ lạc mới truỵ lạc được chứ? | Trước khi đến nỗi thế, hẳn họ cũng đã là người tử tế! Ừ, ít ra thì cũng phải sống ở gia đình cho đến năm mười bảy, mười tám rồi có truỵ lạc mới truỵ lạc được chứ? | – |
| 68 | hoang-le | Bọn Bằng-Vũ cho là thế không thể hoãn, họ bèn quyết đến ngày mai khởi-sự, không cần tâu với Thánh-mẫu. – Hôm đó là ngày 24 tháng 10 năm nhâm dần. | Bọn Bằng-Vũ cho là thế không thể hoãn, họ bèn quyết đến ngày mai khởi-sự, không cần tâu với Thánh-mẫu. – Hôm đó là ngày hai mươi tư tháng mười năm nhâm dần. | – |
| 69 | viet-nam-phong-tuc | Ở về vùng Thanh-Trì thì lại ăn Tết Trùng thập về ngày 21 tháng 10. Đại để nhà quê là vì việc gặt hái đã xong, nhớ đến công tiên-nông mà cúng tế, và an ủi cho sự khó nhọc một ngày. | Ở về vùng Thanh-Trì thì lại ăn Tết Trùng thập về ngày hai mươi mốt tháng mười. Đại để nhà quê là vì việc gặt hái đã xong, nhớ đến công tiên-nông mà cúng tế, và an ủi cho sự khó nhọc một ngày. | – |
| 70 | dong-duong | Về năm 1893, người Xiêm tàn-phá tỉnh Trấn-Ninh cũng độc-ác như vậy. Vào giữa hai lần tàn-phá này thì xứ Lào lại bị người Hồ (Les Hos) là nòi giống Tầu tàn-hại. | Về năm một nghìn tám trăm chín mươi ba, người Xiêm tàn-phá tỉnh Trấn-Ninh cũng độc-ác như vậy. Vào giữa hai lần tàn-phá này thì xứ Lào lại bị người Hồ (Les Hos) là nòi giống Tầu tàn-hại. | foreign Hos, Les |

## Sample: Abbreviations (35 of 225 distinct)

| # | book | input (`text_display`) | output (`text_tts`) | flags |
|---|---|---|---|---|
| 71 | cung-oan-1905 | L'ODALISQUE MÉCONTENTE | L'ODALISQUE MÉCONTENTE | foreign MÉCONTENTE, ODALISQUE; abbr ODALISQUE |
| 72 | tat-den | Phiên bản có bản quét, có thể xác minh của tác phẩm này có thể sửa đổi tại Mục lục:Tat den.pdf. | Phiên bản có bản quét, có thể xác minh của tác phẩm này có thể sửa đổi tại Mục lục:Tat den.pdf. | foreign pdf; abbr den.pdf. |
| 73 | lam-di | những sự kiêu ngạo, những điều phạm thượng v.v... | những sự kiêu ngạo, những điều phạm thượng vân vân. | – |
| 74 | leu-chong | Lúc ấy, tôi thấy cố nói với cụ trưởng họ thế này: " Làng K.Q.Đ. ở cạnh đường xứ, chỗ gân sông đông, trước kia là đất làng Vân. | Lúc ấy, tôi thấy cố nói với cụ trưởng họ thế này: " Làng K.Q.Đ. ở cạnh đường xứ, chỗ gân sông đông, trước kia là đất làng Vân. | abbr K.Q.Đ. |
| 75 | viec-lang | Bước rảo chừng hơn một tiếng đồng hồ, tôi cố phấn đấu với thần Hạn bạt và đi cho chóng đến cổng làng K.Q. để được nhờ sức che chở dưới bóng mát của một cây đa cổ thụ. | Bước rảo chừng hơn một tiếng đồng hồ, tôi cố phấn đấu với thần Hạn bạt và đi cho chóng đến cổng làng K.Q. để được nhờ sức che chở dưới bóng mát của một cây đa cổ thụ. | abbr K.Q. |
| 76 | nua-chung-xuan | Lộc không trả lời, cúi xuống cầm viên gạch vạch đi vạch lại xuống đất hai chữ Ng.Y. Mai tò mò nhìn theo, rồi cười, Lộc ngửng lên hỏi: | Lộc không trả lời, cúi xuống cầm viên gạch vạch đi vạch lại xuống đất hai chữ Ng.Y. Mai tò mò nhìn theo, rồi cười, Lộc ngửng lên hỏi: | abbr Ng.Y. |
| 77 | hoang-le | GIẤY PHÉP CỦA SỞ T.T T.T. | GIẤY PHÉP CỦA SỞ T.T T.T. | abbr T.T. |
| 78 | viet-nam-phong-tuc | Ví dụ, cha mẹ là Lần thì đặt là Thần, cha mẹ là Nhăng thì con đặt là Nhố, hoặc cha mẹ là Đào thì con đặt là Mận, cha mẹ là Sung thì con đặt là Vả, v.v... | Ví dụ, cha mẹ là Lần thì đặt là Thần, cha mẹ là Nhăng thì con đặt là Nhố, hoặc cha mẹ là Đào thì con đặt là Mận, cha mẹ là Sung thì con đặt là Vả, vân vân. | – |
| 79 | dong-duong | Henri CUCHEROUSSET | Henri CUCHEROUSSET | foreign CUCHEROUSSET, Henri; abbr CUCHEROUSSET |
| 80 | luat-thu-do-2012 | 2. Pháp lệnh Thủ đô Hà Nội số 29/2000/PL-UBTVQH ngày 28 tháng 12 năm 2000 hết hiệu lực kể từ ngày Luật này có hiệu lực. | hai. Pháp lệnh Thủ đô Hà Nội số hai mươi chín/hai nghìn/PL-UBTVQH ngày hai mươi tám tháng mười hai năm hai nghìn hết hiệu lực kể từ ngày Luật này có hiệu lực. | symbol `/`; abbr PL, UBTVQH; check slash |
| 81 | cung-oan-1905 | L'ODALISQUE | L'ODALISQUE | foreign ODALISQUE; abbr ODALISQUE |
| 82 | leu-chong | Về sau có ông họ Đinh - cố có nói tên nhưng tôi quên mất - có ông họ Đinh ở K.Q.Đ. thi đỗ tiến sĩ, mới cắm khu đất ấy làm dinh. Rồi thì những kẻ tôi tớ cũng theo đến mà ở. | Về sau có ông họ Đinh - cố có nói tên nhưng tôi quên mất - có ông họ Đinh ở K.Q.Đ. thi đỗ tiến sĩ, mới cắm khu đất ấy làm dinh. Rồi thì những kẻ tôi tớ cũng theo đến mà ở. | abbr K.Q.Đ. |
| 83 | viec-lang | Sở dĩ xảy ra án mạng, chỉ vì một quân "ông cụ". Cha con ông Thư, trước kia chỉ là những người ngụ cư ở làng K.Q., theo tục lệ nhà quê, hạng dân ngụ cư, bao giờ cũng bị khinh rẻ. | Sở dĩ xảy ra án mạng, chỉ vì một quân "ông cụ". Cha con ông Thư, trước kia chỉ là những người ngụ cư ở làng K.Q., theo tục lệ nhà quê, hạng dân ngụ cư, bao giờ cũng bị khinh rẻ. | abbr K.Q. |
| 84 | nua-chung-xuan | Chàng sực nhớ tới cái giấy bạc đựng trong phong bì của người ký tên Ng.Y. gửi cho Mai. Hay Họa Sĩ chính là Ng.Y?... Nhưng nếu Họa Sĩ Ng.Y thời lẽ gì lại đưa trả Lộc hai chục bạc? | Chàng sực nhớ tới cái giấy bạc đựng trong phong bì của người ký tên Ng.Y. gửi cho Mai. Hay Họa Sĩ chính là Ng.Y?... Nhưng nếu Họa Sĩ Ng.Y thời lẽ gì lại đưa trả Lộc hai chục bạc? | abbr Ng.Y. |
| 85 | hoang-le | Bấy giờ quận Huy lại còn thu-dụng nhiều tay anh tài, đặt ra nhiều ngạch liêu-thuộc, ví như những chức tả, hữu tham-quân v.v... Thế là thiên-hạ lại đồn lầm rằng: Quận Huy sắp sửa làm phản. | Bấy giờ quận Huy lại còn thu-dụng nhiều tay anh tài, đặt ra nhiều ngạch liêu-thuộc, ví như những chức tả, hữu tham-quân vân vân. Thế là thiên-hạ lại đồn lầm rằng: Quận Huy sắp sửa làm phản. | – |
| 86 | viet-nam-phong-tuc | Nhà thờ.– Bao nhiêu con cháu dòng dõi trong một họ lập chung một nhà thờ Thủy-tổ, gọi là Mổ-tộc (Trần-tộc, Nguyễn-tộc, v.v...) từ-đường. | Nhà thờ.– Bao nhiêu con cháu dòng dõi trong một họ lập chung một nhà thờ Thủy-tổ, gọi là Mổ-tộc (Trần-tộc, Nguyễn-tộc, vân vân) từ-đường. | – |
| 87 | dong-duong | S.M. Sisavang-Vong, Roi de Luang Prabang | S.M. Sisavang-Vong, Roi de Luang Prabang | foreign Prabang, Sisavang; abbr S.M. |
| 88 | luat-thu-do-2012 | chống HIV/AIDS · Phòng, chống rửa tiền · Phòng, chống tác hại của rượu, bia · Phòng, chống tác hại của thuốc lá · Phòng, chống tham nhũng · Phòng, | chống HIV/AIDS · Phòng, chống rửa tiền · Phòng, chống tác hại của rượu, bia · Phòng, chống tác hại của thuốc lá · Phòng, chống tham nhũng · Phòng, | symbol `/` `·`; abbr AIDS, HIV |
| 89 | cung-oan-1905 | EDMOND NORDEMANN | EDMOND NORDEMANN | foreign NORDEMANN; abbr EDMOND, NORDEMANN |
| 90 | leu-chong | Theo đúng lệ đó, thì hết thảy những chữ có nghĩa không hay, như "bạo" là "tợn", "hôn" là "tối", "cách" là "đấm", "sát" là "giết" v.v... không được đặt trên các chữ có nghĩa là vua, | Theo đúng lệ đó, thì hết thảy những chữ có nghĩa không hay, như "bạo" là "tợn", "hôn" là "tối", "cách" là "đấm", "sát" là "giết" vân vân không được đặt trên các chữ có nghĩa là vua, | – |
| 91 | viec-lang | Trong cái hạnh phúc của loài người, ổng không mong gì hơn thế, nếu như làng ổng không có cái đình. Khổ vì cái làng Đ.Tr. nhà ổng tuy không phải làng văn vật, nhưng mà rất có trật tự. | Trong cái hạnh phúc của loài người, ổng không mong gì hơn thế, nếu như làng ổng không có cái đình. Khổ vì cái làng Đ.Tr. nhà ổng tuy không phải làng văn vật, nhưng mà rất có trật tự. | abbr Đ.Tr. |
| 92 | hoang-le | Nếu như " lực bất tòng tâm ", thì xin theo cách " tồn cổ ", mong được Thiên-triều thương-xót v.v. | Nếu như " lực bất tòng tâm ", thì xin theo cách " tồn cổ ", mong được Thiên-triều thương-xót vân vân. | – |
| 93 | viet-nam-phong-tuc | Tiểu-tường.– Được một năm thì giỗ đầu gọi là lễ tiểu-tường. Bấy giờ mới trừ bỏ đồ hung phục như đồ sô gai, gậy mũ, v.v... Nhưng vẫn còn mặc đồ tang chế cho hết ba năm. | Tiểu-tường.– Được một năm thì giỗ đầu gọi là lễ tiểu-tường. Bấy giờ mới trừ bỏ đồ hung phục như đồ sô gai, gậy mũ, vân vân. Nhưng vẫn còn mặc đồ tang chế cho hết ba năm. | – |
| 94 | dong-duong | S.M. Sisowath, Roi du Cambodge. | S.M. Sisowath, Roi du Cambodge. | foreign Cambodge, Sisowath; abbr S.M. |
| 95 | cung-oan-1905 | DIRECTEUR DU COLLÈGE QUỐC-HỌC, À HUẾ. | DIRECTEUR DU COLLÈGE QUỐC-HỌC, À HUẾ. | foreign COLLÈGE, DIRECTEUR; abbr DIRECTEUR |
| 96 | leu-chong | - À còn sót nhỉ. Những quyển khiếm tỵ cũng như những quyền phạm húy, khiếm đài, bất túc, khiếm trang, bạch tự, thiệp tích, tì ố, phạm trường quy v.v... phần nhiều không được chấm hết. | - À còn sót nhỉ. Những quyển khiếm tỵ cũng như những quyền phạm húy, khiếm đài, bất túc, khiếm trang, bạch tự, thiệp tích, tì ố, phạm trường quy vân vân phần nhiều không được chấm hết. | – |
| 97 | viec-lang | - Thưa ông cháu ở C.L. | - Thưa ông cháu ở C.L. | abbr C.L. |
| 98 | viet-nam-phong-tuc | Sáng mồng một Tết thì làm cỗ cúng Gia-tiên và cúng cả Thổ công, Táo quân, Nghệ sư, v.v... cỗ bàn to nhỏ thế nào cũng được, nhưng làm sao cũng phải có bánh chưng, cá kho, giò, chả, dưa hành, | Sáng mồng một Tết thì làm cỗ cúng Gia-tiên và cúng cả Thổ công, Táo quân, Nghệ sư, vân vân cỗ bàn to nhỏ thế nào cũng được, nhưng làm sao cũng phải có bánh chưng, cá kho, giò, chả, dưa hành, | – |
| 99 | dong-duong | ACHEVÉ D'IMPRIMER EN DÉCEMBRE MCMXXVI POUR | ACHEVÉ D'IMPRIMER EN DÉCEMBRE MCMXXVI POUR | roman MCMXXVI; foreign DÉCEMBRE, IMPRIMER; abbr IMPRIMER, POUR |
| 100 | cung-oan-1905 | OFFICIER D'ACADÉMIE | OFFICIER D'ACADÉMIE | foreign ACADÉMIE, OFFICIER; abbr OFFICIER |
| 101 | leu-chong | Bấy giờ quan giám thí đại thần và các quan đọc quyển, truyền lô, duyệt quyển, kình dẫn, di phong, thu trưởng, ấn quyển, điện bảng v.v... đều đã mặc áo đại trào chực sẵn ở đó. | Bấy giờ quan giám thí đại thần và các quan đọc quyển, truyền lô, duyệt quyển, kình dẫn, di phong, thu trưởng, ấn quyển, điện bảng vân vân đều đã mặc áo đại trào chực sẵn ở đó. | – |
| 102 | viec-lang | Ở làng V.Đ. Ông chủ nhà trọ của tôi đáng lẽ cũng là bậc sướng. | Ở làng V.Đ. Ông chủ nhà trọ của tôi đáng lẽ cũng là bậc sướng. | abbr V.Đ. |
| 103 | viet-nam-phong-tuc | ông nghè đất, con thiềm thừ, v.v... Có nhà một vụ Tết, bán các đồ ấy được tới một vài trăm bạc. Mười năm nay họ lại chế ra đồ chơi bằng sắt tây, cũng tranh được mối lợi của trẻ con ít nhiều. | ông nghè đất, con thiềm thừ, vân vân. Có nhà một vụ Tết, bán các đồ ấy được tới một vài trăm bạc. Mười năm nay họ lại chế ra đồ chơi bằng sắt tây, cũng tranh được mối lợi của trẻ con ít nhiều. | – |
| 104 | dong-duong | LES ÉDITIONS DE " L'ÉVEIL ÉCONOMIQUE " SUR | LES ÉDITIONS DE " L'ÉVEIL ÉCONOMIQUE " SUR | foreign ÉCONOMIQUE, ÉDITIONS; abbr LES, SUR |
| 105 | cung-oan-1905 | TOUS DROITS RÉSERVÉS | TOUS DROITS RÉSERVÉS | foreign RÉSERVÉS; abbr DROITS, TOUS |

## Sample: Roman numerals (30 of 213 distinct)

| # | book | input (`text_display`) | output (`text_tts`) | flags |
|---|---|---|---|---|
| 106 | luc-van-tien | I | một | – |
| 107 | cung-oan-1905 | I. - | một. - | – |
| 108 | tat-den | V | năm | – |
| 109 | lam-di | I – | một – | – |
| 110 | viet-nam-phong-tuc | I. | một. | – |
| 111 | dong-duong | ĐÔNG-DƯƠNG KINH-TẾ BÁO–HÀ NỘI–MCMXXVI | ĐÔNG-DƯƠNG KINH-TẾ BÁO–HÀ NỘI–MCMXXVI | roman MCMXXVI |
| 112 | hien-phap-1946 | Chương II: Nghĩa vụ và Quyền lợi Công dân | Chương hai: Nghĩa vụ và Quyền lợi Công dân | – |
| 113 | luat-thu-do-2012 | Chương II. Chính sách xây dựng, phát triển và quản lý thủ đô | Chương hai. Chính sách xây dựng, phát triển và quản lý thủ đô | – |
| 114 | luc-van-tien | II | hai | – |
| 115 | cung-oan-1905 | II. - | hai. - | – |
| 116 | tat-den | VI | sáu | – |
| 117 | lam-di | II – | hai – | – |
| 118 | viet-nam-phong-tuc | V. | năm. | – |
| 119 | dong-duong | Chương thứ II | Chương thứ hai | – |
| 120 | hien-phap-1946 | Chương III: Nghị viện nhân dân | Chương ba: Nghị viện nhân dân | – |
| 121 | luat-thu-do-2012 | Chương III. Trách nhiệm xây dựng, phát triển và quản lý thủ đô | Chương ba. Trách nhiệm xây dựng, phát triển và quản lý thủ đô | – |
| 122 | luc-van-tien | III | ba | – |
| 123 | cung-oan-1905 | III.- | ba.- | – |
| 124 | tat-den | VII | bảy | – |
| 125 | lam-di | III – | ba – | – |
| 126 | viet-nam-phong-tuc | X. | mười. | – |
| 127 | dong-duong | Chương thứ III | Chương thứ ba | – |
| 128 | hien-phap-1946 | Chương IV: Chính phủ | Chương bốn: Chính phủ | – |
| 129 | luat-thu-do-2012 | Chương IV. Điều khoản thi hành | Chương bốn. Điều khoản thi hành | – |
| 130 | luc-van-tien | IV | bốn | – |
| 131 | cung-oan-1905 | IV.- | bốn.- | – |
| 132 | tat-den | VIII | tám | – |
| 133 | lam-di | IV – | bốn – | – |
| 134 | viet-nam-phong-tuc | XV. | mười lăm. | – |
| 135 | dong-duong | Chương thứ IV | Chương thứ tư | – |

## Sample: Foreign words (35 of 222 distinct)

| # | book | input (`text_display`) | output (`text_tts`) | flags |
|---|---|---|---|---|
| 136 | luc-van-tien | Thương thầy Đồng tửcao xa, | Thương thầy Đồng tửcao xa, | foreign tửcao |
| 137 | chinh-phu-ngam | Tự tùng biệt hậu Ðông Nam kiếu | Tự tùng biệt hậu Đông Nam kiếu | – |
| 138 | cung-oan-1905 | MÉCONTENTE | MÉCONTENTE | foreign MÉCONTENTE |
| 139 | lam-di | giấy surglacé. | giấy surglacé. | foreign surglacé |
| 140 | leu-chong | Phiên bản có bản quét, có thể xác minh của tác phẩm này có thể sửa đổi tại Mục lục:Leu chong.pdf. | Phiên bản có bản quét, có thể xác minh của tác phẩm này có thể sửa đổi tại Mục lục:Leu chong.pdf. | foreign pdf |
| 141 | viec-lang | "Nhưng vì chúng tôi là một lớp người bị bỏ sót trong lđá tre xanh, con mắt của phái trí thức ít khi ngó tới. | "Nhưng vì chúng tôi là một lớp người bị bỏ sót trong lđá tre xanh, con mắt của phái trí thức ít khi ngó tới. | foreign lđá |
| 142 | nua-chung-xuan | Em cười đáp lại: "Thì chị là chị anh Trọng cũng như chị em chứ gì!" Câu trả lời của em kihến chị Diên rơm rớm nước mắt thở dài. | Em cười đáp lại: "Thì chị là chị anh Trọng cũng như chị em chứ gì!" Câu trả lời của em kihến chị Diên rơm rớm nước mắt thở dài. | foreign kihến |
| 143 | hoang-le | – Chỉ sợ táhnh-thượng chê gái Bắc-hà quê mùa mà thôi. Nếu như thánh-thượng rộng lượng bao-dong, sự đó kể cũng không khó. | – Chỉ sợ táhnh-thượng chê gái Bắc-hà quê mùa mà thôi. Nếu như thánh-thượng rộng lượng bao-dong, sự đó kể cũng không khó. | foreign táhnh |
| 144 | viet-nam-phong-tuc | Gia sản của cha mẹ để lại, cũng người anh cả được hưởng phần lợi hơn, mà công việc trong nhà nhhư là ma chay giỗ tết, người anh cũng phải chịu phần nặng. | Gia sản của cha mẹ để lại, cũng người anh cả được hưởng phần lợi hơn, mà công việc trong nhà nhhư là ma chay giỗ tết, người anh cũng phải chịu phần nặng. | foreign nhhư |
| 145 | dong-duong | Sa Majesté Bao-Dai. | Sa Majesté Bao-Dai. | foreign Majesté |
| 146 | luat-thu-do-2012 | thuỷ lợi do thành phố Hà Nội quản lý vượt quá khả năng cân đối của ngân sách địa phương thì Chính phủ trình Quốc hội quyết định hỗ trợ ngân sách trung ương cho ngân sách Thủ đôaH để triển khai thực | thuỷ lợi do thành phố Hà Nội quản lý vượt quá khả năng cân đối của ngân sách địa phương thì Chính phủ trình Quốc hội quyết định hỗ trợ ngân sách trung ương cho ngân sách Thủ đôaH để triển khai thực | foreign đôaH |
| 147 | chinh-phu-ngam | Tuyết mai do vị thức Ðông phong, | Tuyết mai do vị thức Đông phong, | – |
| 148 | cung-oan-1905 | (Poème populaire annamite) | (Poème populaire annamite) | foreign Poème, annamite, populaire |
| 149 | lam-di | Tác giả xin đề Freud, Goethe, Schiller, Yên-đổ, Nguyễn-công-Trứ, cắt nghĩa cho các ngài nghe rằng sự dâm có là điều bẩn thỉu không đáng nói đến chăng, tưởng cũng đã đủ. | Tác giả xin đề Freud, Goethe, Schiller, Yên-đổ, Nguyễn-công-Trứ, cắt nghĩa cho các ngài nghe rằng sự dâm có là điều bẩn thỉu không đáng nói đến chăng, tưởng cũng đã đủ. | foreign Freud, Goethe, Schiller |
| 150 | leu-chong | Luôn hồi tùng tùng thứ ba, các cậu lại đều quay tròn ngọn cờ và răm rắp lui về chỗ cũ. Đến hồi tùng tùng thứ tư, cờ lại múa bốn cậu lạicùng bước vào giữa đường. | Luôn hồi tùng tùng thứ ba, các cậu lại đều quay tròn ngọn cờ và răm rắp lui về chỗ cũ. Đến hồi tùng tùng thứ tư, cờ lại múa bốn cậu lạicùng bước vào giữa đường. | foreign lạicùng |
| 151 | nua-chung-xuan | Ai đi qua con đường thiên lý, xa trông thấy thôn Xuân Ðỉnh tất cũng thấy sau mấy tòa nhà ngói, đến hơn chục cây thóc, cao chót vót ngất từng mây, như những chòm lính canh ở các phủ huyện vậy. | Ai đi qua con đường thiên lý, xa trông thấy thôn Xuân Đỉnh tất cũng thấy sau mấy tòa nhà ngói, đến hơn chục cây thóc, cao chót vót ngất từng mây, như những chòm lính canh ở các phủ huyện vậy. | – |
| 152 | hoang-le | Ngựa què, hạc quận Tbị Duật bắt sống. Gia Vũ, Hoàng Đăng liệu chừng không thể chống lại, đều chạy vào nẻo Thượng-hiệp. | Ngựa què, hạc quận Tbị Duật bắt sống. Gia Vũ, Hoàng Đăng liệu chừng không thể chống lại, đều chạy vào nẻo Thượng-hiệp. | foreign Tbị |
| 153 | viet-nam-phong-tuc | Anh em bạn thăm nhau, mỗi người đưa một cánh danh-thiếp đỏ, đề mấy chữ tên. Mấy năm nay thì nhiều người dùng cạt-vi-dích (carte visite). Trước kia đi lại lễ bái phiền lắm, nay nghe đã dần dần bỏ rồi. | Anh em bạn thăm nhau, mỗi người đưa một cánh danh-thiếp đỏ, đề mấy chữ tên. Mấy năm nay thì nhiều người dùng cạt-vi-dích (carte visite). Trước kia đi lại lễ bái phiền lắm, nay nghe đã dần dần bỏ rồi. | foreign carte, visite |
| 154 | dong-duong | Vua Sisowath xứ Cao-mên. | Vua Sisowath xứ Cao-mên. | foreign Sisowath |
| 155 | chinh-phu-ngam | Đào hoa dĩ bạn Ðông phong khứ | Đào hoa dĩ bạn Đông phong khứ | – |
| 156 | cung-oan-1905 | Orné d'une gravure | Orné d'une gravure | foreign Orné, gravure, une |
| 157 | lam-di | Vậy mà vấn đề giáo-dục cái dâm quan trọng đến nỗi bao nhiêu giấy mực rồi cũng chưa là đủ. Một giáo-sư trường Đại-Học ở Berlin ông W. Liepmann đã phải nói: | Vậy mà vấn đề giáo-dục cái dâm quan trọng đến nỗi bao nhiêu giấy mực rồi cũng chưa là đủ. Một giáo-sư trường Đại-Học ở Berlin ông W. Liepmann đã phải nói: | foreign Berlin, Liepmann |
| 158 | leu-chong | Hết cuộc chuyệnn phiếm, một cậu học trò thay lượt cậu trước đọc cuốn Trung dung. Rồi một cậu nữa lại tiếp cậu này đọc cuốn Tống sử. Mặt trời đã cao, cuộc nghe sách của học trò trung tập mới hết. | Hết cuộc chuyệnn phiếm, một cậu học trò thay lượt cậu trước đọc cuốn Trung dung. Rồi một cậu nữa lại tiếp cậu này đọc cuốn Tống sử. Mặt trời đã cao, cuộc nghe sách của học trò trung tập mới hết. | foreign chuyệnn |
| 159 | nua-chung-xuan | Ðược ông chồng luôn luôn ngủ bên nhà mình, cô ba lên mặt hãnh diện với hàng xóm láng giềng lắm, và tỏ ý tôn kính chồng như một ông quan lớn vậy: ra vào rón rén, | Được ông chồng luôn luôn ngủ bên nhà mình, cô ba lên mặt hãnh diện với hàng xóm láng giềng lắm, và tỏ ý tôn kính chồng như một ông quan lớn vậy: ra vào rón rén, | – |
| 160 | viet-nam-phong-tuc | Như ngày mười bốn Juillet là một ngày mới kéo lại dân quyền, ngày ấy mới đích đáng là ngày ăn Tết. Hoặc ngày sinh nhật của một Giáo tổ, cũng nên kỷ niệm để cho nhớ đến gốc đạo của mình. | Như ngày mười bốn Juillet là một ngày mới kéo lại dân quyền, ngày ấy mới đích đáng là ngày ăn Tết. Hoặc ngày sinh nhật của một Giáo tổ, cũng nên kỷ niệm để cho nhớ đến gốc đạo của mình. | foreign Juillet |
| 161 | dong-duong | EXEMPLAIRES SUR PAPIER EN PÂTE DE BAMBOU | EXEMPLAIRES SUR PAPIER EN PÂTE DE BAMBOU | foreign EXEMPLAIRES; abbr BAMBOU, EXEMPLAIRES, PAPIER, SUR |
| 162 | chinh-phu-ngam | Lương thời tiết Diêu hoàng Ngụy tử giá Ðông phong | Lương thời tiết Diêu hoàng Ngụy tử giá Đông phong | – |
| 163 | cung-oan-1905 | Transcrit et publié | Transcrit et publié | foreign Transcrit, publié |
| 164 | lam-di | của đức Chúa Jésus Chris chúng ta. | của đức Chúa Jésus Chris chúng ta. | foreign Chris, Jésus |
| 165 | leu-chong | Như quên cả sự oi bức, ngườii ta xúm nhau đến hơn chục người ngó vào quyển văn. | Như quên cả sự oi bức, ngườii ta xúm nhau đến hơn chục người ngó vào quyển văn. | foreign ngườii |
| 166 | nua-chung-xuan | - Cô em với ông già ở đâu? Ðến có việc gì? | - Cô em với ông già ở đâu? Đến có việc gì? | – |
| 167 | viet-nam-phong-tuc | Mà ăn thì có phiền văn gì đâu, ngày Tết đầu năm chẳng qua anh em đưa cái " carte visite " thăm nhau là cùng, nghỉ một ngày làm việc, cũng như ngày chủ nhật mà thôi. | Mà ăn thì có phiền văn gì đâu, ngày Tết đầu năm chẳng qua anh em đưa cái " carte visite " thăm nhau là cùng, nghỉ một ngày làm việc, cũng như ngày chủ nhật mà thôi. | foreign carte, visite |
| 168 | dong-duong | ORNEMENTS DIVERS ILLUSTRANT CETTE | ORNEMENTS DIVERS ILLUSTRANT CETTE | foreign ILLUSTRANT, ORNEMENTS; abbr CETTE, DIVERS, ILLUSTRANT, ORNEMENTS |
| 169 | chinh-phu-ngam | Kim niên dĩ quy Ðông lân thiến | Kim niên dĩ quy Đông lân thiến | – |
| 170 | cung-oan-1905 | par | par | foreign par |

## Sample: Special punctuation (30 of 1138 distinct)

| # | book | input (`text_display`) | output (`text_tts`) | flags |
|---|---|---|---|---|
| 171 | luc-van-tien | Vân Tiên Cổ Tích Tân Truyện - 雲僊古跡新傳 | Vân Tiên Cổ Tích Tân Truyện - 雲僊古跡新傳 | Hán characters |
| 172 | chinh-phu-ngam | 天地風塵 | 天地風塵 | Hán characters |
| 173 | cung-oan-1905 | 曲吟怨宮 | 曲吟怨宮 | Hán characters |
| 174 | tat-den | Phụ lục 2 | Phụ lục hai | – |
| 175 | lam-di | TRONG Sông Hương số 4, tôi có bài "Trả lời cho một ông cố đạo". Hôm nay người ta đã biết rõ ông cố đạo J. M. Thích. | TRONG Sông Hương số bốn, tôi có bài "Trả lời cho một ông cố đạo". Hôm nay người ta đã biết rõ ông cố đạo J. M. Thích. | – |
| 176 | leu-chong | Chương 2 | Chương hai | – |
| 177 | nua-chung-xuan | Rồi cô lại tưởng tới cái danh thiếp. Ba chữ tên với con số nhà 244 cô vẫn nhớ rành mạch, song cô cũng lấy ra đọc lại. | Rồi cô lại tưởng tới cái danh thiếp. Ba chữ tên với con số nhà hai trăm bốn mươi tư cô vẫn nhớ rành mạch, song cô cũng lấy ra đọc lại. | – |
| 178 | hoang-le | 派文家吳 | 派文家吳 | Hán characters |
| 179 | viet-nam-phong-tuc | – Trong sách " Bắc-Hộ-Lục " có hỏi rằng: Tục Lĩnh-Nam nhà giàu đẻ được con 3 ngày hoặc đầy tháng, thì tắm cho con, làm một bữa tiệc, gọi là đoàn-du-phạn (nghĩa là bữa cơm tròn trặn trơn tru). | – Trong sách " Bắc-Hộ-Lục " có hỏi rằng: Tục Lĩnh-Nam nhà giàu đẻ được con ba ngày hoặc đầy tháng, thì tắm cho con, làm một bữa tiệc, gọi là đoàn-du-phạn (nghĩa là bữa cơm tròn trặn trơn tru). | – |
| 180 | dong-duong | – Sự tiến-bộ vật-chất từ năm 1918. | – Sự tiến-bộ vật-chất từ năm một nghìn chín trăm mười tám. | – |
| 181 | hien-phap-1946 | Điều thứ 2 | Điều thứ hai | – |
| 182 | luat-thu-do-2012 | Điều 2. Vị trí, vai trò của Thủ đô | Điều hai. Vị trí, vai trò của Thủ đô | – |
| 183 | chinh-phu-ngam | 有怨兮分攜 | 有怨兮分攜 | Hán characters |
| 184 | cung-oan-1905 | 形像繪並語法大譯囘五爲分 | 形像繪並語法大譯囘五爲分 | Hán characters |
| 185 | lam-di | Vì bài "Vì Chúa" ra đời, ông ấy làm chủ bút, ngay ở số 1 đã có bài trả lời cho tôi. | Vì bài "Vì Chúa" ra đời, ông ấy làm chủ bút, ngay ở số một đã có bài trả lời cho tôi. | – |
| 186 | nua-chung-xuan | - Ban nãy, em đi qua phố H., thấy anh Lộc ngồi nói chuyện với một bà ở trong nhà số 224. Bà ta người còn khỏe và khuôn mặt trông giống khuôn mặt anh Lộc lắm. | - Ban nãy, em đi qua phố H., thấy anh Lộc ngồi nói chuyện với một bà ở trong nhà số hai trăm hai mươi tư. Bà ta người còn khỏe và khuôn mặt trông giống khuôn mặt anh Lộc lắm. | – |
| 187 | hoang-le | 皇黎一統誌 | 皇黎一統誌 | Hán characters |
| 188 | viet-nam-phong-tuc | Lo lắng cho con. – Con độ 14, 15 tuổi trở lên, cha mẹ đã đem lòng lo bề gia-thất, con trai thì mong dựng vợ, con gái thì mong gả chồng. | Lo lắng cho con. – Con độ mười bốn, mười lăm tuổi trở lên, cha mẹ đã đem lòng lo bề gia-thất, con trai thì mong dựng vợ, con gái thì mong gả chồng. | – |
| 189 | dong-duong | Kiến-văn = điều biết mới. | Kiến-văn = điều biết mới. | symbol `=` |
| 190 | hien-phap-1946 | Nhân dân có quyền bãi miễn các đại biểu mình đã bầu ra, theo điều thứ 41 và 61. | Nhân dân có quyền bãi miễn các đại biểu mình đã bầu ra, theo điều thứ bốn mươi mốt và sáu mươi mốt. | – |
| 191 | luat-thu-do-2012 | 2. Ngoại thành là khu vực gồm các huyện, thị xã của thành phố Hà Nội. | hai. Ngoại thành là khu vực gồm các huyện, thị xã của thành phố Hà Nội. | – |
| 192 | chinh-phu-ngam | 不洗妾心愁 | 不洗妾心愁 | Hán characters |
| 193 | cung-oan-1905 | 訂重旻低吳教掌場學國 | 訂重旻低吳教掌場學國 | Hán characters |
| 194 | lam-di | Trong bài của ông chủ bút J. M. Thích ở "Vì Chúa" số 1 có hai phần: Một phần lớn chỉ-trích từng câu từng lời của bức thơ tôi đăng ở Sông Hương số 4: | Trong bài của ông chủ bút J. M. Thích ở "Vì Chúa" số một có hai phần: Một phần lớn chỉ-trích từng câu từng lời của bức thơ tôi đăng ở Sông Hương số bốn: | – |
| 195 | nua-chung-xuan | - Trời ơi1 Em tôi giỏi quá! Thông thạo cả điển tích kia đấy. Nhưng đào ấy thì quyết rằng không phải đào tiên, vì vừa xanh vừa chát. | - Trời ơi một Em tôi giỏi quá! Thông thạo cả điển tích kia đấy. Nhưng đào ấy thì quyết rằng không phải đào tiên, vì vừa xanh vừa chát. | – |
| 196 | hoang-le | ＝ Chúa không thương tôi, Chúa nỡ bỏ tôi vò-võ một mình! Tôi xin liều thân mà chết theo Chúa. | ＝ Chúa không thương tôi, Chúa nỡ bỏ tôi vò-võ một mình! Tôi xin liều thân mà chết theo Chúa. | symbol `＝` |
| 197 | viet-nam-phong-tuc | 9.– Tết táo quân. Hai mươi ba tháng chạp là Tết Táo quân. Ta thường cho hôm ấy là ngày vua bếp lên chầu trời. | chín.– Tết táo quân. Hai mươi ba tháng chạp là Tết Táo quân. Ta thường cho hôm ấy là ngày vua bếp lên chầu trời. | – |
| 198 | dong-duong | Kỷ-luật = lề lối để làm việc gì. | Kỷ-luật = lề lối để làm việc gì. | symbol `=` |
| 199 | hien-phap-1946 | Nhân dân có quyền phúc quyết về Hiến pháp và những việc quan hệ đến vận mệnh quốc gia, theo điều thứ 32 và 70. | Nhân dân có quyền phúc quyết về Hiến pháp và những việc quan hệ đến vận mệnh quốc gia, theo điều thứ ba mươi hai và bảy mươi. | – |
| 200 | luat-thu-do-2012 | 3. Nhà nước ưu tiên đầu tư và có chính sách thu hút các nguồn lực để phát huy tiềm năng, thế mạnh của Thủ đô, Vùng Thủ đô nhằm xây dựng, phát triển và bảo vệ Thủ đô. | ba. Nhà nước ưu tiên đầu tư và có chính sách thu hút các nguồn lực để phát huy tiềm năng, thế mạnh của Thủ đô, Vùng Thủ đô nhằm xây dựng, phát triển và bảo vệ Thủ đô. | – |

## Flagged outputs outside the samples (622 segments, first 60)

Segments whose TTS text still has digits, symbols, Hán characters, Roman numerals, URLs, or a risky reading to check (`check *`).

| # | book | input (`text_display`) | output (`text_tts`) | flags |
|---|---|---|---|---|
| 201 | chinh-phu-ngam | 紅顏多屯 | 紅顏多屯 | Hán characters |
| 202 | chinh-phu-ngam | 悠悠彼蒼兮誰造因 | 悠悠彼蒼兮誰造因 | Hán characters |
| 203 | chinh-phu-ngam | 鼓鼙聲動長城月 | 鼓鼙聲動長城月 | Hán characters |
| 204 | chinh-phu-ngam | 烽火影照甘泉雲 | 烽火影照甘泉雲 | Hán characters |
| 205 | chinh-phu-ngam | 九重按劍起當席 | 九重按劍起當席 | Hán characters |
| 206 | chinh-phu-ngam | 半夜飛檄傳將軍 | 半夜飛檄傳將軍 | Hán characters |
| 207 | chinh-phu-ngam | 清平三百年天下 | 清平三百年天下 | Hán characters |
| 208 | chinh-phu-ngam | 從此戎衣屬武臣 | 從此戎衣屬武臣 | Hán characters |
| 209 | chinh-phu-ngam | 使星天門催曉發 | 使星天門催曉發 | Hán characters |
| 210 | chinh-phu-ngam | 行人重法輕離別 | 行人重法輕離別 | Hán characters |
| 211 | chinh-phu-ngam | 弓箭兮在腰 | 弓箭兮在腰 | Hán characters |
| 212 | chinh-phu-ngam | 妻孥兮別袂 | 妻孥兮別袂 | Hán characters |
| 213 | chinh-phu-ngam | 獵獵旌旗兮出塞愁 | 獵獵旌旗兮出塞愁 | Hán characters |
| 214 | chinh-phu-ngam | 喧喧簫鼓兮辭家怨 | 喧喧簫鼓兮辭家怨 | Hán characters |
| 215 | chinh-phu-ngam | 有愁兮契闊 | 有愁兮契闊 | Hán characters |
| 216 | chinh-phu-ngam | 良人二十吳門豪 | 良人二十吳門豪 | Hán characters |
| 217 | chinh-phu-ngam | 投筆硯兮事弓刀 | 投筆硯兮事弓刀 | Hán characters |
| 218 | chinh-phu-ngam | 直把連城獻明聖 | 直把連城獻明聖 | Hán characters |
| 219 | chinh-phu-ngam | 願將尺劍斬天驕 | 願將尺劍斬天驕 | Hán characters |
| 220 | chinh-phu-ngam | 丈夫千里志馬革 | 丈夫千里志馬革 | Hán characters |
| 221 | chinh-phu-ngam | 泰山一擲輕鴻毛 | 泰山一擲輕鴻毛 | Hán characters |
| 222 | chinh-phu-ngam | 便辭閨閫從征戰 | 便辭閨閫從征戰 | Hán characters |
| 223 | chinh-phu-ngam | 西風鳴鞭出渭橋 | 西風鳴鞭出渭橋 | Hán characters |
| 224 | chinh-phu-ngam | 渭橋頭清水溝 | 渭橋頭清水溝 | Hán characters |
| 225 | chinh-phu-ngam | 清水邊青草途 | 清水邊青草途 | Hán characters |
| 226 | chinh-phu-ngam | 送君處兮心悠悠 | 送君處兮心悠悠 | Hán characters |
| 227 | chinh-phu-ngam | 君登途兮妾恨不如駒 | 君登途兮妾恨不如駒 | Hán characters |
| 228 | chinh-phu-ngam | 君臨流兮妾恨不如舟 | 君臨流兮妾恨不如舟 | Hán characters |
| 229 | chinh-phu-ngam | 清清有流水 | 清清有流水 | Hán characters |
| 230 | chinh-phu-ngam | 青青有芳草 | 青青有芳草 | Hán characters |
| 231 | chinh-phu-ngam | 不忘妾心憂 | 不忘妾心憂 | Hán characters |
| 232 | chinh-phu-ngam | 語復語兮執君手 | 語復語兮執君手 | Hán characters |
| 233 | chinh-phu-ngam | 步一步兮牽君襦 | 步一步兮牽君襦 | Hán characters |
| 234 | chinh-phu-ngam | 妾心隨君似明月 | 妾心隨君似明月 | Hán characters |
| 235 | chinh-phu-ngam | 君心萬里千山箭 | 君心萬里千山箭 | Hán characters |
| 236 | chinh-phu-ngam | 擲離杯兮舞龍泉 | 擲離杯兮舞龍泉 | Hán characters |
| 237 | chinh-phu-ngam | 橫征槊兮指虎穴 | 橫征槊兮指虎穴 | Hán characters |
| 238 | chinh-phu-ngam | 云隨介子獵樓蘭 | 云隨介子獵樓蘭 | Hán characters |
| 239 | chinh-phu-ngam | 笑向蠻溪談馬援 | 笑向蠻溪談馬援 | Hán characters |
| 240 | chinh-phu-ngam | 君穿壯服紅如霞 | 君穿壯服紅如霞 | Hán characters |
| 241 | chinh-phu-ngam | 君騎驍馬白如雪 | 君騎驍馬白如雪 | Hán characters |
| 242 | chinh-phu-ngam | 驍馬兮鸞鈴 | 驍馬兮鸞鈴 | Hán characters |
| 243 | chinh-phu-ngam | 征鼓兮人行 | 征鼓兮人行 | Hán characters |
| 244 | chinh-phu-ngam | 須臾中兮對面 | 須臾中兮對面 | Hán characters |
| 245 | chinh-phu-ngam | 頃刻裡兮分程 | 頃刻裡兮分程 | Hán characters |
| 246 | chinh-phu-ngam | 分程兮河梁 | 分程兮河梁 | Hán characters |
| 247 | chinh-phu-ngam | 徘徊兮路旁 | 徘徊兮路旁 | Hán characters |
| 248 | chinh-phu-ngam | 路旁一望兮旆央央 | 路旁一望兮旆央央 | Hán characters |
| 249 | chinh-phu-ngam | 前車兮北細柳 | 前車兮北細柳 | Hán characters |
| 250 | chinh-phu-ngam | 後騎兮西長楊 | 後騎兮西長楊 | Hán characters |
| 251 | chinh-phu-ngam | 騎車相擁君臨塞 | 騎車相擁君臨塞 | Hán characters |
| 252 | chinh-phu-ngam | 楊柳那知妾斷腸 | 楊柳那知妾斷腸 | Hán characters |
| 253 | chinh-phu-ngam | 去去落梅聲漸遠 | 去去落梅聲漸遠 | Hán characters |
| 254 | chinh-phu-ngam | 行行征旆色何忙 | 行行征旆色何忙 | Hán characters |
| 255 | chinh-phu-ngam | 望雲去兮郎別妾 | 望雲去兮郎別妾 | Hán characters |
| 256 | chinh-phu-ngam | 望山歸兮妾思郎 | 望山歸兮妾思郎 | Hán characters |
| 257 | chinh-phu-ngam | 郎去程兮濛雨外 | 郎去程兮濛雨外 | Hán characters |
| 258 | chinh-phu-ngam | 妾歸處兮昨夜房 | 妾歸處兮昨夜房 | Hán characters |
| 259 | chinh-phu-ngam | 歸去兩回顧 | 歸去兩回顧 | Hán characters |
| 260 | chinh-phu-ngam | 雲青兮山蒼 | 雲青兮山蒼 | Hán characters |

## Leftover symbols in `text_tts`

| symbol | code point | count |
|---|---|---|
| `·` | U+00B7 Middle Dot | 209 |
| `=` | U+003D Equals Sign | 77 |
| `•` | U+2022 Bullet | 9 |
| `/` | U+002F Solidus | 5 |
| `\\` | U+005C Reverse Solidus | 2 |
| `＝` | U+FF1D Fullwidth Equals Sign | 2 |
| `[` | U+005B Left Square Bracket | 2 |
| `}` | U+007D Right Curly Bracket | 2 |

## Foreign / non-Vietnamese words left in `text_tts` (top 80)

Tokens that are not a valid Vietnamese syllable (lexicon candidates: French and English words, proper names, romanizations).

| word | count | word | count | word | count | word | count |
|---|---|---|---|---|---|---|---|
| des | 8 | Jésus | 8 | Hanoï | 8 | Christ | 6 |
| Une | 6 | Hanoi | 5 | Jehovah | 4 | Prabang | 4 |
| Tonkin | 4 | Pnom | 4 | Annam | 4 | Angkor | 4 |
| Cochinchine | 4 | annamite | 3 | une | 3 | Les | 3 |
| les | 3 | Saint | 3 | Paul | 3 | prise | 3 |
| Kontoum | 3 | Khmer | 3 | Palais | 3 | Royal | 3 |
| Gengis | 3 | bord | 3 | Musée | 3 | ODALISQUE | 2 |
| MÉCONTENTE | 2 | pdf | 2 | Liepmann | 2 | café | 2 |
| mère | 2 | Paris | 2 | carte | 2 | visite | 2 |
| Eve | 2 | Joseph | 2 | Maria | 2 | Pigneau | 2 |
| Béhaine | 2 | Hànội | 2 | Alex | 2 | Varenne | 2 |
| Sisavang | 2 | Sisowath | 2 | EXTRÊME | 2 | BROCHURE | 2 |
| INDOCHINE | 2 | Temple | 2 | près | 2 | Dakto | 2 |
| aujourd | 2 | Malaisie | 2 | Bangkok | 2 | Singapour | 2 |
| Louis | 2 | Art | 2 | Tonlé | 2 | Battambang | 2 |
| Normands | 2 | Francs | 2 | Alexandre | 2 | route | 2 |
| Mihirakula | 2 | Savannakhet | 2 | Pagode | 2 | Construction | 2 |
| Port | 2 | hôpital | 2 | Doumer | 2 | Fleuve | 2 |
| Rouge | 2 | Catinat | 2 | Mines | 2 | Charbon | 2 |
| Hongay | 2 | commercial | 2 | Pétrus | 2 | maison | 2 |

## Abbreviation-like tokens left in `text_tts` (lexicon seeds)

`[A-ZĐ]{2,}` and `x.y.` tokens that are neither a Vietnamese syllable nor a Roman numeral, after the built-in abbreviation table was applied.

| token | count | example |
|---|---|---|
| `Đ.C.` | 4 | lại từ chợ Xa đài về bến đò Đ.C. cho bọn B.Đ. một gánh lá trầu hoặc các  |
| `B.Đ.` | 4 | ại từ chợ Xa đài về bến đò Đ.C. cho bọn B.Đ. một gánh lá trầu hoặc các hàng vặt. Đườ |
| `V.Đ.` | 3 | Ở làng V.Đ. Ông chủ nhà trọ của tôi đáng lẽ cũng là |
| `M.H.` | 3 | Hơn một năm nay, cả làng M.H. ai cũng ái ngại cho ông Linh Phúc. |
| `LES` | 3 | LES ÉDITIONS DE " L'ÉVEIL ÉCONOMIQUE " SUR |
| `ODALISQUE` | 2 | L'ODALISQUE MÉCONTENTE |
| `K.Q.Đ.` | 2 | cố nói với cụ trưởng họ thế này: " Làng K.Q.Đ. ở cạnh đường xứ, chỗ gân sông đông, trư |
| `K.Q.` | 2 | n Hạn bạt và đi cho chóng đến cổng làng K.Q. để được nhờ sức che chở dưới bóng mát c |
| `T.T.` | 2 | à người làng tôi. Nó vẫn kéo xe cho ông T.T. Rồi ông lại nhìn người kia và nói: |
| `Ng.Y.` | 2 | gạch vạch đi vạch lại xuống đất hai chữ Ng.Y. Mai tò mò nhìn theo, rồi cười, Lộc ngửn |
| `S.M.` | 2 | S.M. Sisavang-Vong, Roi de Luang Prabang |
| `SUR` | 2 | LES ÉDITIONS DE " L'ÉVEIL ÉCONOMIQUE " SUR |
| `ORIENT` | 2 | LES PRESSES DE L'IMPRIMERIE D'EXTRÊME-ORIENT |
| `HANOI` | 2 | A HANOI (Tonkin) |
| `CETTE` | 2 | CETTE BROCHURE A ÉTÉ TIRÉE A CENT MILLE |
| `BROCHURE` | 2 | CETTE BROCHURE A ÉTÉ TIRÉE A CENT MILLE |
| `DES` | 2 | DES PAPETERIES DE L'INDOCHINE (DAPCAU-VIÉTR |
| `INDOCHINE` | 2 | DES PAPETERIES DE L'INDOCHINE (DAPCAU-VIÉTRI) |
| `ART` | 2 | DE L'OUVRAGE "L'ART A HUÉ". |
| `EDMOND` | 1 | EDMOND NORDEMANN |
| `NORDEMANN` | 1 | EDMOND NORDEMANN |
| `DIRECTEUR` | 1 | DIRECTEUR DU COLLÈGE QUỐC-HỌC, À HUẾ. |
| `OFFICIER` | 1 | OFFICIER D'ACADÉMIE |
| `PRIX` | 1 | PRIX... không đô la hai mươi |
| `TOUS` | 1 | TOUS DROITS RÉSERVÉS |
| `DROITS` | 1 | TOUS DROITS RÉSERVÉS |
| `FIN` | 1 | FIN. – CHUNG TẤT |
| `den.pdf.` | 1 | phẩm này có thể sửa đổi tại Mục lục:Tat den.pdf. |
| `Đ.Tr.` | 1 |  ổng không có cái đình. Khổ vì cái làng Đ.Tr. nhà ổng tuy không phải làng văn vật, nh |
| `C.L.` | 1 | - Thưa ông cháu ở C.L. |
| `T.B.` | 1 | liền vác luôn chiếc đòn gánh xuống làng T.B. gánh thuê cho mụ hàng cháo một gánh "ch |
| `Đ.G.` | 1 | nhằm phiên chợ Đình, cái chợ mà cả làng Đ.G. đều sống về nó. Tôi đi đến đầu làng ấy  |
| `B.X.` | 1 | ải là chỗ quen thuộc, vì trọ trong làng B.X. đã lâu nên tôi cũng có biết mặt, biết t |
| `H.Đ.` | 1 |  chạy mưa, tôi cứ trông thẳng cổng làng H.Đ. cắm đầu đi thật rảo bước. |
| `C.Đ.` | 1 | Nội - Thái Nguyên, vẫn bị tài xế "om" ở C.Đ. để đón khách, hoặc ăn cơm. |
| `CUCHEROUSSET` | 1 | Henri CUCHEROUSSET |
| `IMPRIMER` | 1 | ACHEVÉ D'IMPRIMER EN DÉCEMBRE MCMXXVI POUR |
| `POUR` | 1 | ACHEVÉ D'IMPRIMER EN DÉCEMBRE MCMXXVI POUR |
| `PRESSES` | 1 | LES PRESSES DE L'IMPRIMERIE D'EXTRÊME-ORIENT |
| `IMPRIMERIE` | 1 | LES PRESSES DE L'IMPRIMERIE D'EXTRÊME-ORIENT |
| `CENT` | 1 | CETTE BROCHURE A ÉTÉ TIRÉE A CENT MILLE |
| `MILLE` | 1 | CETTE BROCHURE A ÉTÉ TIRÉE A CENT MILLE |
| `EXEMPLAIRES` | 1 | EXEMPLAIRES SUR PAPIER EN PÂTE DE BAMBOU |
| `PAPIER` | 1 | EXEMPLAIRES SUR PAPIER EN PÂTE DE BAMBOU |
| `BAMBOU` | 1 | EXEMPLAIRES SUR PAPIER EN PÂTE DE BAMBOU |
| `PAPETERIES` | 1 | DES PAPETERIES DE L'INDOCHINE (DAPCAU-VIÉTRI) |
| `DAPCAU` | 1 | DES PAPETERIES DE L'INDOCHINE (DAPCAU-VIÉTRI) |
| `BANDEAUX` | 1 | LES BANDEAUX, CULS-DE-LAMPE ET |
| `CULS` | 1 | LES BANDEAUX, CULS-DE-LAMPE ET |
| `LAMPE` | 1 | LES BANDEAUX, CULS-DE-LAMPE ET |
| `ORNEMENTS` | 1 | ORNEMENTS DIVERS ILLUSTRANT CETTE |
| `DIVERS` | 1 | ORNEMENTS DIVERS ILLUSTRANT CETTE |
| `ILLUSTRANT` | 1 | ORNEMENTS DIVERS ILLUSTRANT CETTE |
| `SONT` | 1 | BROCHURE SONT EXTRAITS DE LA |
| `EXTRAITS` | 1 | BROCHURE SONT EXTRAITS DE LA |
| `COLLECTION` | 1 | COLLECTION DU "BULLETIN DES AMIS |
| `BULLETIN` | 1 | COLLECTION DU "BULLETIN DES AMIS |
| `AMIS` | 1 | COLLECTION DU "BULLETIN DES AMIS |
| `VIEUX` | 1 | DU VIEUX HUÉ" ET PARTICULIÈREMENT |
| `OUVRAGE` | 1 | DE L'OUVRAGE "L'ART A HUÉ". |
| `IMP` | 1 | IMP. D'EXTRÊME-ORIENT |
| `QH` | 1 |  mươi mốt/hai nghìn không trăm linh một/QH mười; |
| `PL` | 1 | hủ đô Hà Nội số hai mươi chín/hai nghìn/PL-UBTVQH ngày hai mươi tám tháng mười hai |
| `UBTVQH` | 1 | đô Hà Nội số hai mươi chín/hai nghìn/PL-UBTVQH ngày hai mươi tám tháng mười hai năm ha |
| `HIV` | 1 | chống HIV/AIDS · Phòng, chống rửa tiền · Phòng, c |
| `AIDS` | 1 | chống HIV/AIDS · Phòng, chống rửa tiền · Phòng, chống  |

<!-- END GENERATED -->

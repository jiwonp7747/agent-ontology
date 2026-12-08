# /admin/ 글꼴(자체 포함)

외부 CDN·런타임 내려받기 없이 이 폴더의 파일만 쓴다(CSP `default-src 'self'`). Windows·macOS·Linux에서 같은 글꼴로 보이게 하려는 것이다(AGENT-345).

| 파일 | 글꼴 | 출처·버전 | 크기 | sha256 |
| --- | --- | --- | ---: | --- |
| `PretendardVariable.woff2` | Pretendard Variable(가변 굵기 45~920, 한글·라틴) | npm `pretendard@1.3.9`의 `dist/web/variable/woff2/` (원본 [orioncactus/pretendard](https://github.com/orioncactus/pretendard)) | 2,057,688 B | `9599f12fd42fc0bce1cd50b47a0c022e108d7aa64dd0d1bb0ed44f3282d900b4` |
| `JetBrainsMono-Regular.woff2` | JetBrains Mono 400(라틴) | npm `@fontsource/jetbrains-mono@5.3.0`의 `files/jetbrains-mono-latin-400-normal.woff2` | 21,168 B | `14425ba9c695763c1547f48a206b7aa60350a33ae23de09f0407877f3fcd89eb` |
| `JetBrainsMono-Medium.woff2` | JetBrains Mono 500(라틴) | 같은 패키지의 `…latin-500-normal.woff2` | 21,832 B | `cb182feeed4d798ff6961d3c79f7026279448fca0676438aaecb21f3fc39553a` |

- 라이선스는 둘 다 SIL Open Font License 1.1이다(`Pretendard-OFL.txt`, `JetBrainsMono-OFL.txt`). 글꼴 파일은 수정하지 않았다.
- 합계 약 2.1MB. Docker 이미지는 `COPY static ./static`으로 함께 들어간다.
- 코드 값(ID·API 이름·SQL)용 mono는 라틴만 있다. 한글은 Pretendard로 대체된다.
- 글꼴을 바꿀 때는 이 표의 출처·버전·sha256을 함께 고친다.

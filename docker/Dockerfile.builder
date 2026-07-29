# Одноразовая песочница для сборки чужого Flutter-проекта.
#
# Зачем отдельный образ, а не тот же, что у воркера: здесь выполняется
# НЕДОВЕРЕННЫЙ код. build.gradle — это исполняемый Groovy/Kotlin, и присланный
# проект может делать что угодно с правами процесса. Проверено на живой
# системе: до изоляции такой проект читал var/keystores целиком и .env
# с мастер-ключом шифрования.
#
# Поэтому здесь нет ничего лишнего: ни исходников приложения, ни доступа к БД,
# ни Python-зависимостей проекта. Только тулчейн сборки.

FROM debian:bookworm-slim

ARG FLUTTER_VERSION=3.41.5
ARG ANDROID_SDK_TOOLS=11076708
ARG ANDROID_PLATFORM=35
ARG ANDROID_BUILD_TOOLS=35.0.0
# Версию NDK задаёт Gradle-плагин Flutter. Ставим заранее: контейнер работает
# от непривилегированного пользователя и не может доустановить её на лету,
# а если бы и мог — качал бы гигабайт на каждую сборку.
ARG ANDROID_NDK=28.2.13676358

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8

RUN apt-get update && apt-get install -y --no-install-recommends \
        curl git unzip xz-utils zip ca-certificates \
        openjdk-17-jdk-headless \
        libglu1-mesa \
    && rm -rf /var/lib/apt/lists/*

ENV JAVA_HOME=/usr/lib/jvm/java-17-openjdk-arm64
ENV ANDROID_SDK_ROOT=/opt/android-sdk
ENV FLUTTER_HOME=/opt/flutter

# JAVA_HOME отличается на amd64 и arm64 — определяем фактический путь
RUN JH="$(dirname "$(dirname "$(readlink -f "$(command -v javac)")")")" \
    && echo "JAVA_HOME=$JH" > /etc/profile.d/java.sh \
    && ln -sfn "$JH" /opt/java

ENV JAVA_HOME=/opt/java

RUN mkdir -p ${ANDROID_SDK_ROOT}/cmdline-tools \
    && curl -fsSL -o /tmp/tools.zip \
        "https://dl.google.com/android/repository/commandlinetools-linux-${ANDROID_SDK_TOOLS}_latest.zip" \
    && unzip -q /tmp/tools.zip -d ${ANDROID_SDK_ROOT}/cmdline-tools \
    && mv ${ANDROID_SDK_ROOT}/cmdline-tools/cmdline-tools ${ANDROID_SDK_ROOT}/cmdline-tools/latest \
    && rm /tmp/tools.zip

ENV PATH=${PATH}:${ANDROID_SDK_ROOT}/cmdline-tools/latest/bin:${ANDROID_SDK_ROOT}/platform-tools:${FLUTTER_HOME}/bin

RUN yes | sdkmanager --licenses > /dev/null \
    && sdkmanager --install \
        "platform-tools" \
        "platforms;android-${ANDROID_PLATFORM}" \
        "build-tools;${ANDROID_BUILD_TOOLS}" \
        "ndk;${ANDROID_NDK}" > /dev/null

RUN git clone --depth 1 --branch ${FLUTTER_VERSION} \
        https://github.com/flutter/flutter.git ${FLUTTER_HOME} \
    && git config --global --add safe.directory ${FLUTTER_HOME} \
    && flutter config --no-analytics --no-cli-animations \
    && flutter precache --android

# Сборка выполняется от непривилегированного пользователя. Даже если чужой
# build.gradle получит выполнение кода, он не root внутри контейнера.
RUN useradd -m -u 1000 -s /bin/bash builder \
    && mkdir -p /build /cache/gradle /cache/pub \
    && chown -R builder:builder /build /cache ${FLUTTER_HOME} ${ANDROID_SDK_ROOT}

# Кэши общие между сборками — ради скорости. Проект и ключ монтируются
# по одному на сборку, снаружи.
ENV PUB_CACHE=/cache/pub \
    GRADLE_USER_HOME=/cache/gradle \
    HOME=/home/builder

USER builder
WORKDIR /build

# Команду задаёт вызывающий; образ сам по себе ничего не запускает
ENTRYPOINT []
CMD ["flutter", "--version"]

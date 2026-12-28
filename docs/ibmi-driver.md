# IBM i (AS/400)

ErrorEngine reads IBM i through JT400 (JTOpen), IBM's open-source driver: no license, and nothing to install on the IBM i, from version 7.3 on. The driver is written in Java, so it needs two things that do not come with ErrorEngine: Java, and the file of the driver.

## 1. Install Java

Any Java from version 11 on, on the computer of ErrorEngine. The JRE, which only runs programs, is enough; a JDK, made for who writes them, works too.

| On | Install it with |
|----|-----------------|
| Windows | `winget install EclipseAdoptium.Temurin.21.JRE` in a terminal, or the `.msi` file from [Adoptium](https://adoptium.net/temurin/releases/?version=21), JRE for Windows x64, with the choices it proposes |
| Debian, Ubuntu | `sudo apt install default-jre-headless` |
| Red Hat and similar | `sudo dnf install java-21-openjdk-headless` |
| macOS | `brew install --cask temurin@21` |
| Docker | see [Docker](#docker) below |

Nothing else to set, neither `JAVA_HOME` nor the `Path`: ErrorEngine finds Java by itself, without a restart.

The Java of java.com is not the right one: it is version 8, too old. If another program needs it, leave it there: ErrorEngine passes over it and uses the new one.

## 2. Download the driver

It is one file, `jt400.jar`, and goes in the `lib` folder of ErrorEngine. In a terminal opened in the folder of ErrorEngine, on Windows:

```
curl.exe -f -o lib\jt400.jar https://repo1.maven.org/maven2/net/sf/jt400/jt400/20.0.7/jt400-20.0.7.jar
```

On Linux and macOS, with `sudo -u errorengine` in front where ErrorEngine is a service with an account of its own:

```bash
curl -f -o lib/jt400.jar https://repo1.maven.org/maven2/net/sf/jt400/jt400/20.0.7/jt400-20.0.7.jar
```

Or open that address in a browser, and save the file in `lib` with the name `jt400.jar`.

## 3. Check

Open **Settings**: under **Database connections**, among the drivers, IBM i (AS/400) is green. If something is missing, it is written there.

## 4. Create the connection

**DB connections** → **New connection**:

| Field | Value |
|-------|-------|
| Database type | IBM i (AS/400) |
| Host | Name or address of the IBM i |
| Library | The library of your tables, e.g. `MYLIB`: a query can then name `ORDERS` alone, and those of the other libraries as `OTHERLIB.ORDERS`. It can stay empty |
| Username, Password | A user profile of the IBM i, better if it can only read |

Click **Test connection**, then save. There is no port to give. A `;` in the host, the library or the user name is refused: it would add settings of its own to the connection.

## Docker

Java and the driver go into the image. Put `jt400.jar` in `lib` as above, and in `compose.override.yaml`, beside `compose.yaml`:

```yaml
services:
  errorengine:
    build:
      args:
        PACKAGES: default-jre-headless
```

Then `docker compose up -d`.

## If something does not work

### "Java was not found", or "The Java found is too old"

ErrorEngine takes the first Java from version 11 on, looking in `JAVA_HOME`, where the system keeps it, in the `Path`, and in the folders where the installers put it: `C:\Program Files` on Windows, `/usr/lib/jvm` on Linux. If yours is somewhere else, or you want another one, write its folder in `.env`, the one that contains `bin`, and restart ErrorEngine:

```
ERRORENGINE_JAVA_HOME=D:\Java\jre-21
```

The log says which one it uses: `Java 21 started for IBM i, from ...`.

### "jt400.jar not found"

The file is not in the `lib` folder of ErrorEngine, or has another name. Windows can hide the end of a name: what it shows as `jt400.jar` may be `jt400.jar.jar`.

### "Java did not start"

The message says why: for example, a Java for 32 bits does not work with a Python for 64. Install the right one and restart ErrorEngine, which tries to start Java only once.

### Connection refused, or no answer

JT400 talks to the host servers of the IBM i, on the ports 449, 8470, 8471 and 8476: the computer of ErrorEngine must reach them through the firewalls. On the IBM i, `STRHOSTSVR SERVER(*ALL)` starts them.

### The user or the password is refused

Try the same ones in another program, as a 5250 session: the user profile may be disabled, or its password expired. To read the tables, it needs the authority on them and on their library.

## Large objects and binary data

A CLOB, DBCLOB, NCLOB or XML column is read as text. A column of binary data, as a BLOB, a BINARY or a CHAR FOR BIT DATA (CCSID 65535), shows as `<binary>`, and as a key field it makes the check fail. Where it holds text, turn it into text in the query: `CAST(CODE AS CHAR(10) CCSID 37)`, with the CCSID of that text, or `HEX(CODE)`.

## Why Java?

Because the ways without it ask for more. `ibm_db`, the **AS/400 (DB2)** type of ErrorEngine, needs a DB2 Connect license; `pyodbc` needs IBM's ODBC driver, installed on the computer. JT400 is one file, free, and reaches Python through JPype, which is installed with ErrorEngine.

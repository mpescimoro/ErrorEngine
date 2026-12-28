Here goes jt400.jar, the driver of IBM i (AS/400), which does not come with ErrorEngine.
From the folder of ErrorEngine, in a terminal:

  Windows:       curl.exe -f -o lib\jt400.jar https://repo1.maven.org/maven2/net/sf/jt400/jt400/20.0.7/jt400-20.0.7.jar
  Linux, macOS:  curl -f -o lib/jt400.jar https://repo1.maven.org/maven2/net/sf/jt400/jt400/20.0.7/jt400-20.0.7.jar

It also needs Java 11 or later: docs/ibmi-driver.md

Title: Web Service

The AcoustID web service currently supports only two operations, searching in the 
fingerprint database and submitting new fingerprints into the database.

### Usage Guidelines

Remember that this is an open source project, with hopes to provide free and
useful service. Please respect the following guidelines when integrating it
into your application.

 * **No commercial usage** — This service is provided for free for non-commercial
   use only. If you would like to use the service in a commercial application,
   please sign up [here](https://acoustid.biz/).
 * **Rate limiting** — Do not make more than 3 requests per second per user,
   and slow down when asked to. See [Rate Limiting](#rate_limiting).
 * **Don't do anything illegal** — Don't use this service in connection with
   any illegal products or services.
 * **Let us know** — If you are deploying an application that you expect
   to generate significant traffic to this service, please
   <a href="mailto:info@acoustid.org">let us know</a> in advance.

<span id="rate_limiting"></span>
### Rate Limiting

Please keep to about 3 requests per second for each user of your application.

Lookups tend to come in bursts, so at busy times we also limit traffic across
the whole service to keep it from being overloaded. Your application can be
slowed down even while it stays within 3 requests per second.

A request refused by a rate limit gets the HTTP status 429, with error code 14,
<code>too_many_requests</code>. When that happens, wait before trying again,
and wait longer if the next request is refused too. Retrying straight away
only adds to the load that caused the refusal.

The service is shared by everyone who uses it, so please be kind to it.

### Overview

You can use both GET and POST HTTP methods to send requests to the web service,
but since the audio fingerprints get fairly long, compressed POST requests are prefered.

The web service can return results in two formats, XML and JSON. If you don't specify
which one you prefer, it will return JSON.

All text returned by the web service is encoded using UTF-8.

### Compression

Even though compressing HTTP requests is not a common practice, our web server
supports GZip-compressed bodies for HTTP POST requests. If you compress the body
using GZip and set the "Content-Encoding" HTTP header to "gzip", we will decode it
before parsing the parameters.

<span id="api_keys"></span>
### API Keys

Requests carry up to two keys: one says which application is calling, the other on whose
behalf.

#### Application key

Identifies your application. Every request needs one, in the <code>client</code> parameter.
It belongs to you as the developer: [register your application](/new-application) to get it,
and ship it with your application.

The key in the examples on this page is for trying the service out. It stops working after a
few days, so don't use it in your application.

#### User key

Identifies the person using your application, so that what they submit is credited to them
and lookups can be attributed to them. It goes in the <code>user</code> parameter.

 * **Submissions** always need one.
 * **Lookups** may include one, and from **1 January 2027** they require one. A lookup
   without one is then refused with error code 21, <code>user_key_required</code>, which
   tells your application to ask the user to connect.

The key belongs to the user, not to you, so never put one in your application's code. Your
application gets it from the user in one of two ways:

 * **The user copies it.** Everyone who signs in on this website has a key, shown on
   [their API key page](/api-key), which they can paste into your application's settings.
   This key works with any application.
 * **Your application links itself.** It asks for a key with
   [Request a user key link](#request_link) and shows the user a link and a short code. The
   user opens the link, or types the code at <code>https://acoustid.org/link</code> on any
   device, and approves the request; the key your application received then works. This suits
   applications without a convenient way to paste a key, such as a media server on a NAS
   managed through a web interface. A key linked this way works only with the application that
   requested it, the user can disconnect it on [their connected applications page](/my-keys),
   and it stops working after a year without use.

<span id="key_headers"></span>
### Sending API Keys in Headers

Every method that takes the <code>client</code> or <code>user</code> parameter also accepts the
key in an HTTP header instead:

<table class="table">
	<tr>
		<th>Parameter</th>
		<th>Header</th>
	</tr>
	<tr>
		<td>client</td>
		<td>Acoustid-App-Key</td>
	</tr>
	<tr>
		<td>user</td>
		<td>Acoustid-User-Key</td>
	</tr>
</table>

Prefer the headers in new code: a key in a URL ends up in server and proxy logs, browser
history and error reports, while a header does not. If a request carries both, the header is
used. The parameters keep working.

<pre><code>curl https://api.acoustid.org/v2/lookup \
    -H "Acoustid-App-Key: {{ client_api_key }}" \
    -H "Acoustid-User-Key: XXX" \
    -d meta=recordings -d duration=641 -d fingerprint=XXX</code></pre>

### Methods

 * [Lookup by fingerprint](#lookup)
 * [Lookup by track ID](#lookup_by_trackid)
 * [Submit](#submit)
 * [Get submission status](#submission_status)
 * [List AcoustIDs by MBID](#list_by_mbid)
 * [Request a user key link](#request_link)
 * [User key link status](#link_status)

<span id="lookup"></span>
### Lookup by fingerprint

If you have an audio fingerprint generated by [Chromaprint](/chromaprint), you can use
this method to lookup the MusicBrainz metadata associated with this fingerprint.

#### URL

    https://api.acoustid.org/v2/lookup

#### Parameters

<table class="table">
	<tr>
		<th>Name</th>
		<th>Required</th>
		<th>Values</th>
		<th>Description</th>
	</tr>
	<tr>
		<td>format</td>
		<td>no</td>
		<td>json, jsonp, xml</td>
		<td>response format</td>
	</tr>
	<tr>
		<td>jsoncallback</td>
		<td>no</td>
		<td>jsonAcoustidApi</td>
		<td>JSONP callback, only applicable if you select the jsonp format</td>
	</tr>
	<tr>
		<td>client</td>
		<td>yes</td>
		<td>{{ client_api_key }}</td>
		<td>application's API key, or the <a href="#key_headers">Acoustid-App-Key</a> header</td>
	</tr>
	<tr>
		<td>user</td>
		<td>from 2027</td>
		<td>XXX</td>
		<td>user's API key, or the <a href="#key_headers">Acoustid-User-Key</a> header; see <a href="#api_keys">API keys</a></td>
	</tr>
	<tr>
		<td>duration</td>
		<td>yes</td>
		<td>641</td>
		<td>duration of the whole audio file in seconds</td>
	</tr>
	<tr>
		<td>fingerprint</td>
		<td>yes</td>
		<td>AQABz0qUkZ...</td>
		<td>audio fingerprint data</td>
	</tr>
	<tr>
		<td>meta</td>
		<td>no</td>
		<td>recordings, recordingids, releases, releaseids, releasegroups, releasegroupids, tracks, compress, usermeta, sources, isrcs</td>
		<td>returned metadata</td>
	</tr>
</table>

#### Examples

Only AcoustID track IDs (default):

<pre><code><a href="https://api.acoustid.org/v2/lookup?client={{ client_api_key }}&duration=641&fingerprint=AQABz0qUkZK4oOfhL-CPc4e5C_wW2H2QH9uDL4cvoT8UNQ-eHtsE8cceeFJx-LiiHT-aPzhxoc-Opj_eI5d2hOFyMJRzfDk-QSsu7fBxqZDMHcfxPfDIoPWxv9C1o3yg44d_3Df2GJaUQeeR-cb2HfaPNsdxHj2PJnpwPMN3aPcEMzd-_MeB_Ej4D_CLP8ghHjkJv_jh_UDuQ8xnILwunPg6hF2R8HgzvLhxHVYP_ziJX0eKPnIE1UePMByDJyg7wz_6yELsB8n4oDmDa0Gv40hf6D3CE3_wH6HFaxCPUD9-hNeF5MfWEP3SCGym4-SxnXiGs0mRjEXD6fgl4LmKWrSChzzC33ge9PB3otyJMk-IVC6R8MTNwD9qKQ_CC8kPv4THzEGZS8GPI3x0iGVUxC1hRSizC5VzoamYDi-uR7iKPhGSI82PkiWeB_eHijvsaIWfBCWH5AjjCfVxZ1TQ3CvCTclGnEMfHbnZFA8pjD6KXwd__Cn-Y8e_I9cq6CR-4S9KLXqQcsxxoWh3eMxiHI6TIzyPv0M43YHz4yte-Cv-4D16Hv9F9C9SPUdyGtZRHV-OHEeeGD--BKcjVLOK_NCDXMfx44dzHEiOZ0Z44Rf6DH5R3uiPj4d_PKolJNyRJzyu4_CTD2WOvzjKH9GPb4cUP1Av9EuQd8fGCFee4JlRHi18xQh96NLxkCgfWFKOH6WGeoe4I3za4c5hTscTPEZTES1x8kE-9MQPjT8a8gh5fPgQZtqCFj9MDvp6fDx6NCd07bjx7MLR9AhtnFnQ70GjOcV0opmm4zpY3SOa7HiwdTtyHa6NC4e-HN-OfC5-OP_gLe2QDxfUCz_0w9l65HiPAz9-IaGOUA7-4MZ5CWFOlIfe4yUa6AiZGxf6w0fFxsjTOdC6Itbh4mGD63iPH9-RFy909XAMj7mC5_BvlDyO6kGTZKJxHUd4NDwuZUffw_5RMsde5CWkJAgXnDReNEaP6DTOQ65yaD88HoeX8fge-DSeHo9Qa8cTHc80I-_RoHxx_UHeBxrJw62Q34Kd7MEfpCcu6BLeB1ePw6OO4sOF_sHhmB504WWDZiEu8sKPpkcfCT9xfej0o0lr4T5yNJeOvjmu40w-TDmqHXmYgfFhFy_M7tD1o0cO_B2ms2j-ACEEQgQgAIwzTgAGmBIKIImNQAABwgQATAlhDGCCEIGIIM4BaBgwQBogEBIOESEIA8ARI5xAhxEFmAGAMCKAURKQQpQzRAAkCCBQEAKkQYIYIQQxCixCDADCABMAE0gpJIgyxhEDiCKCCIGAEIgJIQByAhFgGACCACMRQEyBAoxQiHiCBCFOECQFAIgAABR2QAgFjCDMA0AUMIoAIMChQghChASGEGeYEAIAIhgBSErnJPPEGWYAMgw05AhiiGHiBBBGGSCQcQgwRYJwhDDhgCSCSSEIQYwILoyAjAIigBFEUQK8gAYAQ5BCAAjkjCCAEEMZAUQAZQCjCCkpCgFMCCiIcVIAZZgilAQAiSHQECOcQAQIc4QClAHAjDDGkAGAMUoBgyhihgEChFCAAWEIEYwIJYwViAAlHCBIGEIEAEIQAoBwwgwiEBAEEEOoEwBY4wRwxAhBgAcKAESIQAwwIowRFhoBhAE">https://api.acoustid.org/v2/lookup?client={{ client_api_key }}&duration=641&fingerprint=AQABz0qUkZK4oOfhL-CPc4e5C_wW2H2QH9uDL4cvoT8UNQ-eHtsE8cceeFJx-LiiHT-aPzhxoc-Opj_eI5d2hOFyMJRzfDk-QSsu7fBxqZDMHcfxPfDIoPWxv9C1o3yg44d_3Df2GJaUQeeR-cb2HfaPNsdxHj2PJnpwPMN3aPcEMzd-_MeB_Ej4D_CLP8ghHjkJv_jh_UDuQ8xnILwunPg6hF2R8HgzvLhxHVYP_ziJX0eKPnIE1UePMByDJyg7wz_6yELsB8n4oDmDa0Gv40hf6D3CE3_wH6HFaxCPUD9-hNeF5MfWEP3SCGym4-SxnXiGs0mRjEXD6fgl4LmKWrSChzzC33ge9PB3otyJMk-IVC6R8MTNwD9qKQ_CC8kPv4THzEGZS8GPI3x0iGVUxC1hRSizC5VzoamYDi-uR7iKPhGSI82PkiWeB_eHijvsaIWfBCWH5AjjCfVxZ1TQ3CvCTclGnEMfHbnZFA8pjD6KXwd__Cn-Y8e_I9cq6CR-4S9KLXqQcsxxoWh3eMxiHI6TIzyPv0M43YHz4yte-Cv-4D16Hv9F9C9SPUdyGtZRHV-OHEeeGD--BKcjVLOK_NCDXMfx44dzHEiOZ0Z44Rf6DH5R3uiPj4d_PKolJNyRJzyu4_CTD2WOvzjKH9GPb4cUP1Av9EuQd8fGCFee4JlRHi18xQh96NLxkCgfWFKOH6WGeoe4I3za4c5hTscTPEZTES1x8kE-9MQPjT8a8gh5fPgQZtqCFj9MDvp6fDx6NCd07bjx7MLR9AhtnFnQ70GjOcV0opmm4zpY3SOa7HiwdTtyHa6NC4e-HN-OfC5-OP_gLe2QDxfUCz_0w9l65HiPAz9-IaGOUA7-4MZ5CWFOlIfe4yUa6AiZGxf6w0fFxsjTOdC6Itbh4mGD63iPH9-RFy909XAMj7mC5_BvlDyO6kGTZKJxHUd4NDwuZUffw_5RMsde5CWkJAgXnDReNEaP6DTOQ65yaD88HoeX8fge-DSeHo9Qa8cTHc80I-_RoHxx_UHeBxrJw62Q34Kd7MEfpCcu6BLeB1ePw6OO4sOF_sHhmB504WWDZiEu8sKPpkcfCT9xfej0o0lr4T5yNJeOvjmu40w-TDmqHXmYgfFhFy_M7tD1o0cO_B2ms2j-ACEEQgQgAIwzTgAGmBIKIImNQAABwgQATAlhDGCCEIGIIM4BaBgwQBogEBIOESEIA8ARI5xAhxEFmAGAMCKAURKQQpQzRAAkCCBQEAKkQYIYIQQxCixCDADCABMAE0gpJIgyxhEDiCKCCIGAEIgJIQByAhFgGACCACMRQEyBAoxQiHiCBCFOECQFAIgAABR2QAgFjCDMA0AUMIoAIMChQghChASGEGeYEAIAIhgBSErnJPPEGWYAMgw05AhiiGHiBBBGGSCQcQgwRYJwhDDhgCSCSSEIQYwILoyAjAIigBFEUQK8gAYAQ5BCAAjkjCCAEEMZAUQAZQCjCCkpCgFMCCiIcVIAZZgilAQAiSHQECOcQAQIc4QClAHAjDDGkAGAMUoBgyhihgEChFCAAWEIEYwIJYwViAAlHCBIGEIEAEIQAoBwwgwiEBAEEEOoEwBY4wRwxAhBgAcKAESIQAwwIowRFhoBhAE</a></code></pre>

    {
      "status": "ok",
      "results": [{
        "id": "9ff43b6a-4f16-427c-93c2-92307ca505e0",
        "score": 1.0
      }]
    }

Include MusicBrainz recording IDs (meta=recordingids):

<pre><code><a href="https://api.acoustid.org/v2/lookup?client={{ client_api_key }}&meta=recordingids&duration=641&fingerprint=AQABz0qUkZK4oOfhL-CPc4e5C_wW2H2QH9uDL4cvoT8UNQ-eHtsE8cceeFJx-LiiHT-aPzhxoc-Opj_eI5d2hOFyMJRzfDk-QSsu7fBxqZDMHcfxPfDIoPWxv9C1o3yg44d_3Df2GJaUQeeR-cb2HfaPNsdxHj2PJnpwPMN3aPcEMzd-_MeB_Ej4D_CLP8ghHjkJv_jh_UDuQ8xnILwunPg6hF2R8HgzvLhxHVYP_ziJX0eKPnIE1UePMByDJyg7wz_6yELsB8n4oDmDa0Gv40hf6D3CE3_wH6HFaxCPUD9-hNeF5MfWEP3SCGym4-SxnXiGs0mRjEXD6fgl4LmKWrSChzzC33ge9PB3otyJMk-IVC6R8MTNwD9qKQ_CC8kPv4THzEGZS8GPI3x0iGVUxC1hRSizC5VzoamYDi-uR7iKPhGSI82PkiWeB_eHijvsaIWfBCWH5AjjCfVxZ1TQ3CvCTclGnEMfHbnZFA8pjD6KXwd__Cn-Y8e_I9cq6CR-4S9KLXqQcsxxoWh3eMxiHI6TIzyPv0M43YHz4yte-Cv-4D16Hv9F9C9SPUdyGtZRHV-OHEeeGD--BKcjVLOK_NCDXMfx44dzHEiOZ0Z44Rf6DH5R3uiPj4d_PKolJNyRJzyu4_CTD2WOvzjKH9GPb4cUP1Av9EuQd8fGCFee4JlRHi18xQh96NLxkCgfWFKOH6WGeoe4I3za4c5hTscTPEZTES1x8kE-9MQPjT8a8gh5fPgQZtqCFj9MDvp6fDx6NCd07bjx7MLR9AhtnFnQ70GjOcV0opmm4zpY3SOa7HiwdTtyHa6NC4e-HN-OfC5-OP_gLe2QDxfUCz_0w9l65HiPAz9-IaGOUA7-4MZ5CWFOlIfe4yUa6AiZGxf6w0fFxsjTOdC6Itbh4mGD63iPH9-RFy909XAMj7mC5_BvlDyO6kGTZKJxHUd4NDwuZUffw_5RMsde5CWkJAgXnDReNEaP6DTOQ65yaD88HoeX8fge-DSeHo9Qa8cTHc80I-_RoHxx_UHeBxrJw62Q34Kd7MEfpCcu6BLeB1ePw6OO4sOF_sHhmB504WWDZiEu8sKPpkcfCT9xfej0o0lr4T5yNJeOvjmu40w-TDmqHXmYgfFhFy_M7tD1o0cO_B2ms2j-ACEEQgQgAIwzTgAGmBIKIImNQAABwgQATAlhDGCCEIGIIM4BaBgwQBogEBIOESEIA8ARI5xAhxEFmAGAMCKAURKQQpQzRAAkCCBQEAKkQYIYIQQxCixCDADCABMAE0gpJIgyxhEDiCKCCIGAEIgJIQByAhFgGACCACMRQEyBAoxQiHiCBCFOECQFAIgAABR2QAgFjCDMA0AUMIoAIMChQghChASGEGeYEAIAIhgBSErnJPPEGWYAMgw05AhiiGHiBBBGGSCQcQgwRYJwhDDhgCSCSSEIQYwILoyAjAIigBFEUQK8gAYAQ5BCAAjkjCCAEEMZAUQAZQCjCCkpCgFMCCiIcVIAZZgilAQAiSHQECOcQAQIc4QClAHAjDDGkAGAMUoBgyhihgEChFCAAWEIEYwIJYwViAAlHCBIGEIEAEIQAoBwwgwiEBAEEEOoEwBY4wRwxAhBgAcKAESIQAwwIowRFhoBhAE">https://api.acoustid.org/v2/lookup?client={{ client_api_key }}&meta=recordingids&duration=641&fingerprint=AQABz0qUkZK4oOfhL-CPc4e5C_wW2H2QH9uDL4cvoT8UNQ-eHtsE8cceeFJx-LiiHT-aPzhxoc-Opj_eI5d2hOFyMJRzfDk-QSsu7fBxqZDMHcfxPfDIoPWxv9C1o3yg44d_3Df2GJaUQeeR-cb2HfaPNsdxHj2PJnpwPMN3aPcEMzd-_MeB_Ej4D_CLP8ghHjkJv_jh_UDuQ8xnILwunPg6hF2R8HgzvLhxHVYP_ziJX0eKPnIE1UePMByDJyg7wz_6yELsB8n4oDmDa0Gv40hf6D3CE3_wH6HFaxCPUD9-hNeF5MfWEP3SCGym4-SxnXiGs0mRjEXD6fgl4LmKWrSChzzC33ge9PB3otyJMk-IVC6R8MTNwD9qKQ_CC8kPv4THzEGZS8GPI3x0iGVUxC1hRSizC5VzoamYDi-uR7iKPhGSI82PkiWeB_eHijvsaIWfBCWH5AjjCfVxZ1TQ3CvCTclGnEMfHbnZFA8pjD6KXwd__Cn-Y8e_I9cq6CR-4S9KLXqQcsxxoWh3eMxiHI6TIzyPv0M43YHz4yte-Cv-4D16Hv9F9C9SPUdyGtZRHV-OHEeeGD--BKcjVLOK_NCDXMfx44dzHEiOZ0Z44Rf6DH5R3uiPj4d_PKolJNyRJzyu4_CTD2WOvzjKH9GPb4cUP1Av9EuQd8fGCFee4JlRHi18xQh96NLxkCgfWFKOH6WGeoe4I3za4c5hTscTPEZTES1x8kE-9MQPjT8a8gh5fPgQZtqCFj9MDvp6fDx6NCd07bjx7MLR9AhtnFnQ70GjOcV0opmm4zpY3SOa7HiwdTtyHa6NC4e-HN-OfC5-OP_gLe2QDxfUCz_0w9l65HiPAz9-IaGOUA7-4MZ5CWFOlIfe4yUa6AiZGxf6w0fFxsjTOdC6Itbh4mGD63iPH9-RFy909XAMj7mC5_BvlDyO6kGTZKJxHUd4NDwuZUffw_5RMsde5CWkJAgXnDReNEaP6DTOQ65yaD88HoeX8fge-DSeHo9Qa8cTHc80I-_RoHxx_UHeBxrJw62Q34Kd7MEfpCcu6BLeB1ePw6OO4sOF_sHhmB504WWDZiEu8sKPpkcfCT9xfej0o0lr4T5yNJeOvjmu40w-TDmqHXmYgfFhFy_M7tD1o0cO_B2ms2j-ACEEQgQgAIwzTgAGmBIKIImNQAABwgQATAlhDGCCEIGIIM4BaBgwQBogEBIOESEIA8ARI5xAhxEFmAGAMCKAURKQQpQzRAAkCCBQEAKkQYIYIQQxCixCDADCABMAE0gpJIgyxhEDiCKCCIGAEIgJIQByAhFgGACCACMRQEyBAoxQiHiCBCFOECQFAIgAABR2QAgFjCDMA0AUMIoAIMChQghChASGEGeYEAIAIhgBSErnJPPEGWYAMgw05AhiiGHiBBBGGSCQcQgwRYJwhDDhgCSCSSEIQYwILoyAjAIigBFEUQK8gAYAQ5BCAAjkjCCAEEMZAUQAZQCjCCkpCgFMCCiIcVIAZZgilAQAiSHQECOcQAQIc4QClAHAjDDGkAGAMUoBgyhihgEChFCAAWEIEYwIJYwViAAlHCBIGEIEAEIQAoBwwgwiEBAEEEOoEwBY4wRwxAhBgAcKAESIQAwwIowRFhoBhAE</a></code></pre>

    {
      "status": "ok",
      "results": [{
        "id": "9ff43b6a-4f16-427c-93c2-92307ca505e0",
        "score": 1.0,
        "recordings": [{
          "id": "38035858-f990-4fbb-b3b2-f2f8b958eeba"
        }]
      }]
    }

And also additional metadata about the recordings from the MusicBrainz database (meta=recordings+releasegroups+compress):

<pre><code><a href="https://api.acoustid.org/v2/lookup?client={{ client_api_key }}&meta=recordings+releasegroups+compress&duration=641&fingerprint=AQABz0qUkZK4oOfhL-CPc4e5C_wW2H2QH9uDL4cvoT8UNQ-eHtsE8cceeFJx-LiiHT-aPzhxoc-Opj_eI5d2hOFyMJRzfDk-QSsu7fBxqZDMHcfxPfDIoPWxv9C1o3yg44d_3Df2GJaUQeeR-cb2HfaPNsdxHj2PJnpwPMN3aPcEMzd-_MeB_Ej4D_CLP8ghHjkJv_jh_UDuQ8xnILwunPg6hF2R8HgzvLhxHVYP_ziJX0eKPnIE1UePMByDJyg7wz_6yELsB8n4oDmDa0Gv40hf6D3CE3_wH6HFaxCPUD9-hNeF5MfWEP3SCGym4-SxnXiGs0mRjEXD6fgl4LmKWrSChzzC33ge9PB3otyJMk-IVC6R8MTNwD9qKQ_CC8kPv4THzEGZS8GPI3x0iGVUxC1hRSizC5VzoamYDi-uR7iKPhGSI82PkiWeB_eHijvsaIWfBCWH5AjjCfVxZ1TQ3CvCTclGnEMfHbnZFA8pjD6KXwd__Cn-Y8e_I9cq6CR-4S9KLXqQcsxxoWh3eMxiHI6TIzyPv0M43YHz4yte-Cv-4D16Hv9F9C9SPUdyGtZRHV-OHEeeGD--BKcjVLOK_NCDXMfx44dzHEiOZ0Z44Rf6DH5R3uiPj4d_PKolJNyRJzyu4_CTD2WOvzjKH9GPb4cUP1Av9EuQd8fGCFee4JlRHi18xQh96NLxkCgfWFKOH6WGeoe4I3za4c5hTscTPEZTES1x8kE-9MQPjT8a8gh5fPgQZtqCFj9MDvp6fDx6NCd07bjx7MLR9AhtnFnQ70GjOcV0opmm4zpY3SOa7HiwdTtyHa6NC4e-HN-OfC5-OP_gLe2QDxfUCz_0w9l65HiPAz9-IaGOUA7-4MZ5CWFOlIfe4yUa6AiZGxf6w0fFxsjTOdC6Itbh4mGD63iPH9-RFy909XAMj7mC5_BvlDyO6kGTZKJxHUd4NDwuZUffw_5RMsde5CWkJAgXnDReNEaP6DTOQ65yaD88HoeX8fge-DSeHo9Qa8cTHc80I-_RoHxx_UHeBxrJw62Q34Kd7MEfpCcu6BLeB1ePw6OO4sOF_sHhmB504WWDZiEu8sKPpkcfCT9xfej0o0lr4T5yNJeOvjmu40w-TDmqHXmYgfFhFy_M7tD1o0cO_B2ms2j-ACEEQgQgAIwzTgAGmBIKIImNQAABwgQATAlhDGCCEIGIIM4BaBgwQBogEBIOESEIA8ARI5xAhxEFmAGAMCKAURKQQpQzRAAkCCBQEAKkQYIYIQQxCixCDADCABMAE0gpJIgyxhEDiCKCCIGAEIgJIQByAhFgGACCACMRQEyBAoxQiHiCBCFOECQFAIgAABR2QAgFjCDMA0AUMIoAIMChQghChASGEGeYEAIAIhgBSErnJPPEGWYAMgw05AhiiGHiBBBGGSCQcQgwRYJwhDDhgCSCSSEIQYwILoyAjAIigBFEUQK8gAYAQ5BCAAjkjCCAEEMZAUQAZQCjCCkpCgFMCCiIcVIAZZgilAQAiSHQECOcQAQIc4QClAHAjDDGkAGAMUoBgyhihgEChFCAAWEIEYwIJYwViAAlHCBIGEIEAEIQAoBwwgwiEBAEEEOoEwBY4wRwxAhBgAcKAESIQAwwIowRFhoBhAE">https://api.acoustid.org/v2/lookup?client={{ client_api_key }}&meta=recordings+releasegroups+compress&duration=641&fingerprint=AQABz0qUkZK4oOfhL-CPc4e5C_wW2H2QH9uDL4cvoT8UNQ-eHtsE8cceeFJx-LiiHT-aPzhxoc-Opj_eI5d2hOFyMJRzfDk-QSsu7fBxqZDMHcfxPfDIoPWxv9C1o3yg44d_3Df2GJaUQeeR-cb2HfaPNsdxHj2PJnpwPMN3aPcEMzd-_MeB_Ej4D_CLP8ghHjkJv_jh_UDuQ8xnILwunPg6hF2R8HgzvLhxHVYP_ziJX0eKPnIE1UePMByDJyg7wz_6yELsB8n4oDmDa0Gv40hf6D3CE3_wH6HFaxCPUD9-hNeF5MfWEP3SCGym4-SxnXiGs0mRjEXD6fgl4LmKWrSChzzC33ge9PB3otyJMk-IVC6R8MTNwD9qKQ_CC8kPv4THzEGZS8GPI3x0iGVUxC1hRSizC5VzoamYDi-uR7iKPhGSI82PkiWeB_eHijvsaIWfBCWH5AjjCfVxZ1TQ3CvCTclGnEMfHbnZFA8pjD6KXwd__Cn-Y8e_I9cq6CR-4S9KLXqQcsxxoWh3eMxiHI6TIzyPv0M43YHz4yte-Cv-4D16Hv9F9C9SPUdyGtZRHV-OHEeeGD--BKcjVLOK_NCDXMfx44dzHEiOZ0Z44Rf6DH5R3uiPj4d_PKolJNyRJzyu4_CTD2WOvzjKH9GPb4cUP1Av9EuQd8fGCFee4JlRHi18xQh96NLxkCgfWFKOH6WGeoe4I3za4c5hTscTPEZTES1x8kE-9MQPjT8a8gh5fPgQZtqCFj9MDvp6fDx6NCd07bjx7MLR9AhtnFnQ70GjOcV0opmm4zpY3SOa7HiwdTtyHa6NC4e-HN-OfC5-OP_gLe2QDxfUCz_0w9l65HiPAz9-IaGOUA7-4MZ5CWFOlIfe4yUa6AiZGxf6w0fFxsjTOdC6Itbh4mGD63iPH9-RFy909XAMj7mC5_BvlDyO6kGTZKJxHUd4NDwuZUffw_5RMsde5CWkJAgXnDReNEaP6DTOQ65yaD88HoeX8fge-DSeHo9Qa8cTHc80I-_RoHxx_UHeBxrJw62Q34Kd7MEfpCcu6BLeB1ePw6OO4sOF_sHhmB504WWDZiEu8sKPpkcfCT9xfej0o0lr4T5yNJeOvjmu40w-TDmqHXmYgfFhFy_M7tD1o0cO_B2ms2j-ACEEQgQgAIwzTgAGmBIKIImNQAABwgQATAlhDGCCEIGIIM4BaBgwQBogEBIOESEIA8ARI5xAhxEFmAGAMCKAURKQQpQzRAAkCCBQEAKkQYIYIQQxCixCDADCABMAE0gpJIgyxhEDiCKCCIGAEIgJIQByAhFgGACCACMRQEyBAoxQiHiCBCFOECQFAIgAABR2QAgFjCDMA0AUMIoAIMChQghChASGEGeYEAIAIhgBSErnJPPEGWYAMgw05AhiiGHiBBBGGSCQcQgwRYJwhDDhgCSCSSEIQYwILoyAjAIigBFEUQK8gAYAQ5BCAAjkjCCAEEMZAUQAZQCjCCkpCgFMCCiIcVIAZZgilAQAiSHQECOcQAQIc4QClAHAjDDGkAGAMUoBgyhihgEChFCAAWEIEYwIJYwViAAlHCBIGEIEAEIQAoBwwgwiEBAEEEOoEwBY4wRwxAhBgAcKAESIQAwwIowRFhoBhAE</a></code></pre>

    {
      "status": "ok",
      "results": [{
        "score": 1.0,
        "id": "9ff43b6a-4f16-427c-93c2-92307ca505e0",
        "recordings": [{
          "duration": 639,
          "releasegroups": [{
            "type": "Album",
            "id": "ddaa2d4d-314e-3e7c-b1d0-f6d207f5aa2f",
            "title": "Before the Dawn Heals Us"
          }],
          "title": "Lower Your Eyelids to Die With the Sun",
          "id": "cd2e7c47-16f5-46c6-a37c-a1eb7bf599ff",
          "artists": [{
            "id": "6d7b7cd4-254b-4c25-83f6-dd20f98ceacd",
            "name": "M83"
          }]
        }]
      }]
    }

<span id="lookup_by_trackid"></span>
### Lookup by track ID

You can also look up data connected to a track ID,
wich is a cluster of fingerprints.

#### URL

    https://api.acoustid.org/v2/lookup

#### Parameters

<table class="table">
	<tr>
		<th>Name</th>
		<th>Required</th>
		<th>Values</th>
		<th>Description</th>
	</tr>
	<tr>
		<td>format</td>
		<td>no</td>
		<td>json, jsonp, xml</td>
		<td>response format</td>
	</tr>
	<tr>
		<td>jsoncallback</td>
		<td>no</td>
		<td>jsonAcoustidApi</td>
		<td>JSONP callback, only applicable if you select the jsonp format</td>
	</tr>
	<tr>
		<td>client</td>
		<td>yes</td>
		<td>{{ client_api_key }}</td>
		<td>application's API key, or the <a href="#key_headers">Acoustid-App-Key</a> header</td>
	</tr>
	<tr>
		<td>user</td>
		<td>from 2027</td>
		<td>XXX</td>
		<td>user's API key, or the <a href="#key_headers">Acoustid-User-Key</a> header; see <a href="#api_keys">API keys</a></td>
	</tr>
	<tr>
		<td>trackid</td>
		<td>yes</td>
		<td>9ff43b6a-4f16-427c-93c2-92307ca505e0</td>
		<td>track id (UUID)</td>
	</tr>
	<tr>
		<td>meta</td>
		<td>no</td>
		<td>recordings, recordingids, releases, releaseids, releasegroups, releasegroupids, tracks, compress, usermeta, sources, isrcs</td>
		<td>returned metadata</td>
	</tr>
</table>

#### Examples

Include MusicBrainz recording IDs (meta=recordingids):

<pre><code><a href="https://api.acoustid.org/v2/lookup?client={{ client_api_key }}&meta=recordingids&trackid=9ff43b6a-4f16-427c-93c2-92307ca505e0">https://api.acoustid.org/v2/lookup?client={{ client_api_key }}&meta=recordingids&trackid=9ff43b6a-4f16-427c-93c2-92307ca505e0</a></code></pre>

    {
      "status": "ok",
      "results": [{
        "recordings": [{
          "id": "cd2e7c47-16f5-46c6-a37c-a1eb7bf599ff"
        }]
        "score": 1.0,
        "id": "9ff43b6a-4f16-427c-93c2-92307ca505e0",
      }]
    }

<span id="submit"></span>
### Submit

The AcoustID database depends on user-submitted content. This method can be used to
submit new audio fingerprints and their corresponding metadata to the database.
Multiple fingerprints can be submitted in one call.

Submissions are processed asynchronously by a background job. If you need to wait
for the submission to be successfully imported, you need to do it on the client side by
checking the submission status endpoint.

While you can submit a fingerprint without any metadata, it is not very useful
to do so. If the file has embedded MusicBrainz tags, please send the MusicBrainz
recording ID. Otherwise you can send the textual metadata.

#### URL

    https://api.acoustid.org/v2/submit

#### Parameters

<table class="table">
	<tr>
		<th>Name</th>
		<th>Required</th>
		<th>Values</th>
		<th>Description</th>
	</tr>
	<tr>
		<td>format</td>
		<td>no</td>
		<td>json, xml</td>
		<td>response format</td>
	</tr>
	<tr>
		<td>client</td>
		<td>yes</td>
		<td>{{ client_api_key }}</td>
		<td>application's API key, or the <a href="#key_headers">Acoustid-App-Key</a> header</td>
	</tr>
	<tr>
		<td>clientversion</td>
		<td>no</td>
		<td>1.0</td>
		<td>application's version</td>
	</tr>
	<tr>
		<td>user</td>
		<td>yes</td>
		<td>9Hg1oNwY</td>
		<td>users's API key</td>
	</tr>
	<tr>
		<td>duration.#</td>
		<td>yes</td>
		<td>641</td>
		<td>duration of the whole audio file in seconds</td>
	</tr>
	<tr>
		<td>fingerprint.#</td>
		<td>yes</td>
		<td>AQABz0qUkZ...</td>
		<td>audio fingerprint data</td>
	</tr>
	<tr>
		<td>bitrate.#</td>
		<td>no</td>
		<td>192</td>
		<td>bitrate of the audio file</td>
	</tr>
	<tr>
		<td>fileformat.#</td>
		<td>no</td>
		<td>MP3, M4A, ...</td>
		<td>file format of the audio file</td>
	</tr>
	<tr>
		<td>mbid.#</td>
		<td>no</td>
		<td>4e0d8649-1f89-44f3-91af-4c0dbee81f28</td>
		<td>corresponding MusicBrainz recording ID</td>
	</tr>
	<tr>
		<td>track.#</td>
		<td>no</td>
		<td>High Hopes</td>
		<td>track title</td>
	</tr>
	<tr>
		<td>artist.#</td>
		<td>no</td>
		<td>Pink Floyd</td>
		<td>track artist</td>
	</tr>
	<tr>
		<td>album.#</td>
		<td>no</td>
		<td>The Division Bell</td>
		<td>album title</td>
	</tr>
	<tr>
		<td>albumartist.#</td>
		<td>no</td>
		<td>Pink Floyd</td>
		<td>album artist</td>
	</tr>
	<tr>
		<td>year.#</td>
		<td>no</td>
		<td>1994</td>
		<td>album release year</td>
	</tr>
	<tr>
		<td>trackno.#</td>
		<td>no</td>
		<td>11</td>
		<td>track number</td>
	</tr>
	<tr>
		<td>discno.#</td>
		<td>no</td>
		<td>1</td>
		<td>disc number</td>
	</tr>
</table>

#### Examples

Standard request:

<pre><code>https://api.acoustid.org/v2/submit?client={{ client_api_key }}&user=XXX&duration=641&fingerprint=XXX</code></pre>

    {
      "status": "ok",
      "submissions": [{
        "id": 123456789,
		"status": "pending"
	  }]
    }

Batch request:

<pre><code>https://api.acoustid.org/v2/submit?client={{ client_api_key }}&user=XXX&&duration.0=641&fingerprint.0=XXX&duration.1=123&fingerprint.1=XXX</code></pre>

    {
      "status": "ok",
      "submissions": [{
        "index": 0,
        "id": 123456789,
        "status": "pending",
	  }, {
        "index": 1,
        "id": 123456790,
        "status": "pending"
	  }]
    }

<span id="submission_status"></span>
### Get submission status

If you submitted an fingerprint and it was imported immediately, you can check
the status of the submission by looking up the ID from the `/v2/submit` call.

#### URL

    https://api.acoustid.org/v2/submission_status

#### Parameters

<table class="table">
	<tr>
		<th>Name</th>
		<th>Required</th>
		<th>Values</th>
		<th>Description</th>
	</tr>
	<tr>
		<td>format</td>
		<td>no</td>
		<td>json, xml</td>
		<td>response format</td>
	</tr>
	<tr>
		<td>client</td>
		<td>yes</td>
		<td>{{ client_api_key }}</td>
		<td>application's API key, or the <a href="#key_headers">Acoustid-App-Key</a> header</td>
	</tr>
	<tr>
		<td>clientversion</td>
		<td>no</td>
		<td>1.0</td>
		<td>application's version</td>
	</tr>
	<tr>
		<td>id</td>
		<td>yes</td>
		<td>123456789</td>
		<td>submission ID, can be used multiple times</td>
	</tr>
</table>

#### Examples

Look up the status of two previously submitted fingerprints:

<pre><code>https://api.acoustid.org/v2/submission_status?client={{ client_api_key }}&id=123456789&id=1234567890</code></pre>

    {
      "status": "ok",
      "submissions": [{
        "id": 123456789,
        "status": "imported",
        "result": {
          "id": "9ff43b6a-4f16-427c-93c2-92307ca505e0"
        }
	  }, {
        "id": 123456790,
        "status": "pending"
	  }]
    }


<span id="list_by_mbid"></span>
### List AcoustIDs by MBID

#### URL

    https://api.acoustid.org/v2/track/list_by_mbid

#### Parameters

<table class="table">
	<tr>
		<th>Name</th>
		<th>Required</th>
		<th>Values</th>
		<th>Description</th>
	</tr>
	<tr>
		<td>format</td>
		<td>no</td>
		<td>json, jsonp, xml</td>
		<td>response format</td>
	</tr>
	<tr>
		<td>jsoncallback</td>
		<td>no</td>
		<td>jsonAcoustidApi</td>
		<td>JSONP callback, only applicable if you select the jsonp format</td>
	</tr>
	<tr>
		<td>mbid</td>
		<td>yes</td>
		<td>4e0d8649-1f89-44f3-91af-4c0dbee81f28</td>
		<td>corresponding MusicBrainz recording ID (can be sent multiple times)</td>
	</tr>
	<tr>
		<td>batch</td>
		<td>no</td>
		<td>0, 1</td>
		<td>use if you want to lookup multiple MBIDs</td>
	</tr>
</table>


<span id="request_link"></span>
### Request a user key link

Starts linking a user key to your application. The response contains the user key, and a
link and code for the user to approve it with. Store the key straight away: it is the key
your application will use from then on, and it starts working when the user approves the
request. Nothing needs to be fetched or replaced afterwards.

Show the user the link, and the code for typing in on another device. While you wait, call
[User key link status](#link_status) every few seconds, and stop at the time given in
<code>expires</code>, after which the code no longer works.

#### URL

    https://api.acoustid.org/v2/user/request_link

#### Parameters

<table class="table">
	<tr>
		<th>Name</th>
		<th>Required</th>
		<th>Values</th>
		<th>Description</th>
	</tr>
	<tr>
		<td>format</td>
		<td>no</td>
		<td>json, xml</td>
		<td>response format</td>
	</tr>
	<tr>
		<td>client</td>
		<td>yes</td>
		<td>{{ client_api_key }}</td>
		<td>application's API key, or the <a href="#key_headers">Acoustid-App-Key</a> header</td>
	</tr>
	<tr>
		<td>device</td>
		<td>no</td>
		<td>living-room-nas</td>
		<td>name of the machine the application runs on, shown to the user when they approve the request; the host name is a good default (at most 100 characters)</td>
	</tr>
	<tr>
		<td>return_url</td>
		<td>no</td>
		<td>http://192.168.1.10:8095/settings</td>
		<td>http or https URL to send the user back to after they approve or decline, for applications with a web interface (at most 2000 characters)</td>
	</tr>
</table>

#### Examples

<pre><code>https://api.acoustid.org/v2/user/request_link?client={{ client_api_key }}&device=living-room-nas</code></pre>

    {
      "status": "ok",
      "user": {
        "apikey": "UzBdV3X80J",
        "link": {
          "code": "WT14-9E3S",
          "url": "https://acoustid.org/link?code=WT14-9E3S",
          "expires": "2026-12-01T12:15:00+00:00"
        }
      }
    }

Requests are limited per IP address. A user only sees where they will be sent back to when they
follow the link; after typing the code on another device, they stay on acoustid.org.


<span id="link_status"></span>
### User key link status

Tells you the state of a user key, so your application can tell waiting for approval from
having to start again. A key from [Request a user key link](#request_link) is rejected by the
other methods until it is approved, with the same error as a wrong key. When that happens,
check its status here before you discard the key.

It works with any user key, not only linked ones. A key the user copied from this website is
always <code>approved</code>, or <code>unknown</code> once they have replaced it with a new one.

#### URL

    https://api.acoustid.org/v2/user/link_status

#### Parameters

<table class="table">
	<tr>
		<th>Name</th>
		<th>Required</th>
		<th>Values</th>
		<th>Description</th>
	</tr>
	<tr>
		<td>format</td>
		<td>no</td>
		<td>json, xml</td>
		<td>response format</td>
	</tr>
	<tr>
		<td>client</td>
		<td>yes</td>
		<td>{{ client_api_key }}</td>
		<td>application's API key, or the <a href="#key_headers">Acoustid-App-Key</a> header</td>
	</tr>
	<tr>
		<td>user</td>
		<td>yes</td>
		<td>XXX</td>
		<td>the user key to check, or the <a href="#key_headers">Acoustid-User-Key</a> header</td>
	</tr>
</table>

#### States

<table class="table">
	<tr>
		<th>State</th>
		<th>What to do</th>
	</tr>
	<tr>
		<td>pending</td>
		<td>Waiting for the user. Keep the key and check again in a few seconds, until <code>expires</code>.</td>
	</tr>
	<tr>
		<td>approved</td>
		<td>The key works.</td>
	</tr>
	<tr>
		<td>declined</td>
		<td>The user declined. Discard the key; ask the user before requesting a new one.</td>
	</tr>
	<tr>
		<td>expired</td>
		<td>The code was not used in time, or the key was not used for a year. Discard the key and request a new link.</td>
	</tr>
	<tr>
		<td>revoked</td>
		<td>The user disconnected your application. Discard the key; ask the user before requesting a new one.</td>
	</tr>
	<tr>
		<td>unknown</td>
		<td>No such key. Discard it and request a new link.</td>
	</tr>
</table>

#### Examples

<pre><code>https://api.acoustid.org/v2/user/link_status?client={{ client_api_key }}&user=UzBdV3X80J</code></pre>

    {
      "status": "ok",
      "key": {
        "state": "pending",
        "expires": "2026-12-01T12:15:00+00:00"
      }
    }

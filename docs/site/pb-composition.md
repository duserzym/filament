# Pb composition with a 207Pb–204Pb double spike

!!! abstract "In short"
    Reduce one unspiked and one spiked Phoenix run into a composition with
    explicit errors, masks, and provenance. The reference and exponential
    uncertainty columns are both available for review.

The composition engine reduces a pair of Phoenix ATONA XLSX exports: an unspiked
run (IC) and a run mixed with a 207Pb–204Pb double spike (DS). It reports
206Pb/204Pb, 207Pb/204Pb, 208Pb/204Pb and four derived ratios, absolute 2 sigma
uncertainties, correlations, and both 1 sigma covariance matrices. It runs
offline with NumPy and openpyxl and needs neither the GUI nor a database.

This implementation follows the supplied 2025 reference reduction, including
its explicitly retained numerical quirks. Synthetic tests verify the equations;
comparison with private MATLAB runs is a separate supervisor check.

## GUI walkthrough

1. Choose **Mode → Pb composition**, or open a folder of Phoenix **208Pb Dyn**
   Excel runs to enter the mode automatically. Dragging runs onto the window also
   works. Review the inferred IC and DS roles in **Import & pairs**.
2. In **Settings**, load a local spike registry TOML, or fetch your lab's 74 spike
   versions from upbdb. The lab's current version is selected when identified.
   Hamelin linear 2025, corrected epsilon mass, intensity 0.2 and 2 SD are the
   defaults. Both uncertainty schemes remain in the full result.
3. Review proposed pairs based on shared sample and step names. Reassign either
   run with its dropdown and confirm each pair. Ambiguous and unpaired runs stay
   visible. The pair row shows p, lambda and any engine error or p warning.
4. In **Review**, choose a run and click cycles in either ratio plot to include or
   exclude them. Shading distinguishes the intensity filter and automatic outlier
   rejection. Mask edits recompute results and have undo/redo history.
5. **Results & export** shows the Table 1 composition columns and two-sigma
   ellipses. Expand the run tables for Tables S1 and S2. Select rows for a
   multivariate weighted mean with fitted relative overdispersion; this display
   does not replace any individual result. Export confirmed pairs to a three-sheet
   Excel workbook or full-precision JSON. Display retains four significant
   uncertainty figures, and exported numeric cells retain the original precision.
6. Choose **Publish to upbdb**, search for the target sample, and choose a Pb
   composition fraction. Creating a new fraction asks you to confirm its sample,
   mineral, material and leach step. **Preview publication** pins both originals,
   masks, parameters, spike version and expected current. Review the preview,
   then **Publish and make current**. A failed step offers a saved retry; a
   current conflict offers a reload and requires a new preview. The publication
   dialog also lists unfinished saved publications after restarting.

Use **File → Save** and **Open Session** for the mode, pairs, settings and mask
history. Saved intensity arrays permit offline review even after originals move.
Publication verifies the original workbooks and requires a database spike version
and its content hash. Once previewed, a saved retry uses its verified local copy
of both originals.

## Headless reduction

```sh
env -u PYTHONPATH .venv/bin/python scripts/pbcomp_reduce.py \
  --spike spike.toml --pair S1-IC S1-DS --json S1.json
```

Repeat `--pair IC DS` to reduce more pairs into the same JSON list.
Use `--scheme rudge_exponential` for exponential uncertainty propagation;
`hamelin_linear_2025` is the default. Add `--legacy-epsilon-mass` only when
comparing epsilon factors against the reference's legacy mass. Every pair must
succeed before the output file is atomically replaced. Errors name the failed
pair and return a nonzero exit status.

The Python entry point is `rawtims.pbcomp.reduce_pair(ic, ds, spike)`.
`rawtims.readers.read_phoenix_pb_composition(path)` is an explicit XLSX reader;
existing run dispatch remains unchanged. The reader requires the ten intensity
columns of the **208Pb Dyn H1-L2** layout and ignores instrument-computed ratios.
It records the original file name, byte SHA256, method, serial number, analysis
file name, and cycle numbers. Numeric cycle rows end at the first nonnumeric
first cell. Missing columns and invalid intensities produce explicit errors.

## Dynamic run reduction

All means are arithmetic. Every standard deviation below is the sample standard
deviation (`ddof=1`). First retain a cycle only when

\[
I_{208,S3}>c\left(\operatorname{mean}(I_{208,S3})+
\operatorname{sd}(I_{208,S3})\right),\qquad c=0.2.
\]

The threshold uses all cycles. The reported mean 208Pb S1 intensity uses the
intensity-retained cycles, before outlier rejection. `min_relative_intensity`
sets \(c\) in the Python API.

For retained cycles define, in this order,

\[
\begin{aligned}
r_1&=I_{207,S1}/I_{206,S1},&r_2&=I_{207,S2}/I_{208,S2},\\
r_3&=I_{207,S2}/I_{206,S2},&r_4&=I_{207,S3}/I_{208,S3},\\
r_5&=I_{204,S1}/I_{206,S1},&r_6&=I_{208,S3}/I_{206,S3},\\
r_{10}&=I_{208,S1}/I_{206,S1},&r_{11}&=I_{208,S2}/I_{206,S2}.
\end{aligned}
\]

Here 206 denotes the exported `Pb206+At206` intensity and 204 denotes
`Pb204+Hg204`. These equations do not add a separate interference correction.

\[
\begin{aligned}
R_{86}&=(r_6r_{10}r_{11})^{1/3},&\bar R_{86}&=\operatorname{mean}(R_{86}),\\
UF_1&=(r_1r_2\bar R_{86})^{1/2},&UF_2&=(r_3r_4\bar R_{86})^{1/2},\\
R_{76}&=(UF_1UF_2)^{1/2},&UF_4&=(r_5r_6)/\bar R_{86}.
\end{aligned}
\]

The six run ratios, in their fixed input order, are
\(1/UF_4,R_{76}/UF_4,R_{86}/UF_4,1/R_{86},R_{76}/R_{86},1/R_{76}\):
206/204, 207/204, 208/204, 206/208, 207/208, 206/207.

One outlier pass retains only cycles whose 206/204 **and** 207/204 are strictly
between their respective mean minus and plus two sample standard deviations.
`outlier_sd` changes this multiplier. The engine then recomputes the dynamic
expressions from the retained \(r\)-values, including \(\bar R_{86}\). It reports
all-cycle, intensity-retained, and outlier-retained counts \(N_1,N_2,N_3\), both
boolean masks, six means, and six 1 sigma percent standard errors:

\[
\%SE=\frac{\operatorname{sd}(R)/\sqrt{N_3}}{\operatorname{mean}(R)}100.
\]

Strict bounds are intentional. A perfectly constant rejection ratio has a
zero-width interval and rejects every cycle. Fewer than two usable cycles is
an error; the engine does not silently change that reference rule.

## Linear and exponential inversion

Let \(T,M,U\) be the spike, DS, and IC primary ratio vectors in the order
206/204, 207/204, 208/204, and let \(d=(2,3,4)\). The linear law solves

\[
A=\left[M-T,\ dM,\ -dU\right],\qquad
A\begin{bmatrix}q\\r\\e_U^{lin}\end{bmatrix}=U-M.
\]

For \(i=1,2,3\), \(u_i=U_i(1+d_i e_U^{lin})\). The four derived linear ratios
are deliberately evaluated as

\[
u_4=\frac{1}{U_1}(1-2e_U^{lin}),\quad
u_5=\frac{1}{U_6}(1+e_U^{lin}),\quad
u_6=\frac{1}{U_4}(1+2e_U^{lin}),\quad
u_7=\frac{1}{U_5}(1+e_U^{lin}).
\]

Here the six \(U\) entries retain the run-ratio ordering above, while
\(u_4,u_5,u_6,u_7\) represent 204/206, 207/206, 208/206, 208/207.

\[
e_M^{lin}=r/(1+q),\quad Q=q/(q+1),\quad
p=\left[1+\frac{1-Q}{Q}\frac{1+u_1+u_2+u_3}{1+T_1+T_2+T_3}\right]^{-1}.
\]

The exponential law uses isotope masses
\((203.97302,205.97444,206.975872,207.976627)\) for 204, 206, 207, 208 and
\(P_i=\ln(m_i/m_{204})\). It solves

\[
f_i=\lambda T_i+(1-\lambda)U_i e^{-\alpha P_i}-M_i e^{-\beta P_i}=0.
\]

The solver works in \(y=(\lambda,(1-\lambda)\alpha,\beta)\), starting from
\([T-U,-UP,MP]y_0=M-U\). With \(N=Ue^{-\alpha P}\) and
\(M_x=Me^{-\beta P}\), each Newton step uses

\[
J=[T-N(1+\alpha P),-NP,M_xP],\qquad y\leftarrow y+J^{-1}(-f).
\]

It stops when the largest absolute step is below \(10^{-17}\), or after 50
iterations. A final residual above \(10^{-13}\max|M|\), a singular solve, or
\(\lambda\notin(0,1)\) is an error. The final sample abundances are normalized
as \(s=(1,N_1,N_2,N_3)/(1+N_1+N_2+N_3)\). Reported ratios are quotients of
these normalized entries, rather than shortcuts using unnormalized \(N\).

Epsilon factors per atomic mass unit are

\[
\epsilon(x)=\frac{(m_a/m_b)^{-x}-1}{m_a-m_b},\quad
e_U=\epsilon(\alpha),\quad e_M=\epsilon(\beta).
\]

Normally \(m_b=203.9730436,m_a=205.9744653\). The legacy option changes only
\(m_a\) to \(205.944653\); it does not change the inversion masses or ratios.

## Uncertainty schemes

The spike and each run supply six **1 sigma** percent errors in the six-ratio
input order. With \(e_i=\%SE_i/100\) and primary ratios \(x\), the covariance is

\[
V_{ii}=(e_ix_i)^2,\quad
V_{12}=x_1x_2(e_1^2+e_2^2-e_6^2)/2,\quad
V_{13}=x_1x_3(e_1^2+e_3^2-e_4^2)/2,\quad
V_{23}=x_2x_3(e_2^2+e_3^2-e_5^2)/2.
\]

### Reference: hamelin_linear_2025

All \(e_U\) and \(u\) in this subsection are **linear-law** quantities.

\[
\begin{aligned}
S&=\operatorname{diag}(1+e_Ud),&R&=\operatorname{diag}(1+q+dr),\\
C_1&=q^2V_T+SV_US+RV_MR,&V_B&=A^{-1}C_1(A^{-1})^T,\\
v_e&=(V_B)_{33},&h&=dU,\\
G&=(A^{-1})_{3,:}\mathbin{\odot}(1+e_Ud),&b&=SV_UG,\\
V_u&=SV_US+v_ehh^T+bh^T+(bh^T)^T.
\end{aligned}
\]

The first three sigmas are \(s_i=\sqrt{(V_u)_{ii}}\), and the derived sigmas are

\[
\begin{aligned}
s_4&=(s_1/u_1)u_4,\\
s_5&=u_5\sqrt{(s_2/u_2)^2+(s_1/u_1)^2-2(V_u)_{12}/(u_2u_1)},\\
s_6&=u_6\sqrt{(s_3/u_3)^2+(s_1/u_1)^2-2(V_u)_{13}/(u_3u_1)},\\
s_7&=u_7\sqrt{(s_3/u_3)^2+(s_2/u_2)^2-2(V_u)_{23}/(u_3u_2)}.
\end{aligned}
\]

The reported absolute uncertainties are \(2s_1,\ldots,2s_7\), attached to the
**exponential-law** ratios. The cross-covariances used for correlations are

\[
c_{76,86}=u_6u_5\left[(s_6/u_6)^2+(s_5/u_5)^2-(s_7/u_7)^2\right]/2,
\]
\[
c_{46,76}=u_5u_4\left[(s_5/u_5)^2+(s_4/u_4)^2-(s_2/u_2)^2\right]/2.
\]

The four correlations are \((V_u)_{21}/(s_2s_1)\),
\((V_u)_{31}/(s_3s_1)\), \(c_{76,86}/(s_5s_6)\), and
\(c_{46,76}/(s_4s_5)\). `Vu` is the primary 1 sigma covariance.

### Check: rudge_exponential

This scheme propagates the exponential solution itself. With the Newton
Jacobian \(J\) above,

\[
K=\begin{bmatrix}1&0&0\\\alpha/(1-\lambda)&1/(1-\lambda)&0\\0&0&1\end{bmatrix},
\]
\[
z_T=-KJ^{-1}(\lambda I),\quad
z_M=-KJ^{-1}[-\operatorname{diag}(e^{-\beta P})],\quad
z_U=-KJ^{-1}[(1-\lambda)\operatorname{diag}(e^{-\alpha P})].
\]

For \(g=-NP\), form \(J_T=g(z_T)_{\alpha,:}\),
\(J_M=g(z_M)_{\alpha,:}\), and
\(J_U=\operatorname{diag}(e^{-\alpha P})+g(z_U)_{\alpha,:}\), where vector products
are outer products. Then

\[
V_N=J_TV_TJ_T^T+J_MV_MJ_M^T+J_UV_UJ_U^T.
\]

Derived sigmas use the quotient derivatives of \(N\). Selecting this scheme
changes the reported errors and correlations and the covariance used for
combination. Both `Vu` and `VN`, plus both sets of absolute errors, remain in
every result for comparison. No covariance projection or implicit error
inflation is applied during pair reduction.

## Spike registry and combination

A spike TOML contains `[spike]` with an `id`, `spike_type = "74"`, and one or more
`[[spike.versions]]` entries. Each version has a `version` string and a
`[spike.versions.ratios]` table containing all six input ratio names. Each ratio
requires `value`, `uncertainty`, and `uncertainty_type`. The native type is
`1sd_rel_pct`. Supported conversions are `1sd`/`2sd` and `1se`/`2se` with
`_rel_pct`, `_rel` (fractional), or `_abs` suffixes. Missing uncertainties are
refused. The last version is the default; `load_spike(..., version=...)` selects
one explicitly. A dictionary with the same structure is also accepted.

`rawtims.pbcomp.combine.combine(results, inflate=True)` combines primary ratio
vectors using their selected-scheme covariances:

\[
W_i=V_i^{-1},\quad V=(\sum W_i)^{-1},\quad
x=V\sum W_ix_i,\quad
\chi^2=\sum(x_i-x)^TW_i(x_i-x),\quad
MSWD=\chi^2/[3(n-1)].
\]

By default the combination fits a single relative overdispersion \(\omega\) by
Gaussian maximum likelihood with
\(\Sigma_i + \omega^2\operatorname{diag}(\mu)^2\). For each trial dispersion,
the generalised weighted mean is iterated until stable; a bounded one-dimensional
search chooses the dispersion, including the exact zero boundary. The returned
covariance is the inverse summed precision at that optimum. MSWD remains the
fixed-effects value above, and `overdispersion_rel` reports \(\omega\). Set
`inflate=False` to retain the fixed-effects mean and internal covariance. A single result has
undefined MSWD (`null` in JSON); empty sets and non-positive-definite
combination covariances are refused. Input spike calibration errors are
included in every pair covariance. Combining results treats their errors as
independent; it does not model a shared spike calibration covariance across
pairs.

## Retained reference quirks

The operation order in the dynamic expressions, strict rejection bounds, the
four linear derived-ratio forms, linear ratios in \(p\), normalized abundance
quotients, and linear uncertainties attached to exponential ratios are all
intentional compatibility choices. The optional legacy epsilon mass is a
separate compatibility choice. They preserve parity with the supplied 2025
reference rather than silently substituting algebraically similar expressions.
The default epsilon mass is the corrected value. The engine makes these
choices reviewable through parameters, linear diagnostics, masks, provenance,
and the independent exponential covariance column.

## References

- Hamelin, B., Manhès, G., Albarède, F. and Allègre, C. J. (1985).
  *Precise lead isotope measurements by the double spike technique: A
  reconsideration*. Geochimica et Cosmochimica Acta 49(1), 173–182.
  [doi:10.1016/0016-7037(85)90202-9](https://doi.org/10.1016/0016-7037(85)90202-9).
- Rudge, J. F., Reynolds, B. C. and Bourdon, B. (2009).
  *The double spike toolbox*. Chemical Geology 265(3–4), 420–431.
  [doi:10.1016/j.chemgeo.2009.05.010](https://doi.org/10.1016/j.chemgeo.2009.05.010).
  The independently implemented equations are attributed in `THIRD_PARTY_NOTICES`.
- Woodhead, J. D. and Hergt, J. M. (1997). *Application of the ‘double spike’
  technique to Pb-isotope geochronology*. Chemical Geology.
  [doi:10.1016/S0009-2541(97)00013-2](https://doi.org/10.1016/S0009-2541(97)00013-2).

